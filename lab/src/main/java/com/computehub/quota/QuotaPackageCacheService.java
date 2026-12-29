package com.computehub.quota;

import com.computehub.config.ComputeHubProperties;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.github.benmanes.caffeine.cache.Cache;
import com.github.benmanes.caffeine.cache.Caffeine;
import com.github.benmanes.caffeine.cache.stats.CacheStats;
import lombok.extern.slf4j.Slf4j;
import org.springframework.stereotype.Service;

import java.time.Duration;
import java.util.Map;
import java.util.Optional;
import java.util.concurrent.*;

/**
 * Caffeine L1 本地缓存 + Redis L2 分布式缓存 二级读抗高峰架构：
 * - L1/L2 空值占位 "__NULL__" 防止恶意不存在 ID 缓存穿透
 * - 写更新采用“先删缓存 -> 更新 DB -> 异步延迟二次删缓存 + Pub/Sub 广播失效”
 * - 任意删缓存异常自动写入 CompensationService 补偿队列，保障最终一致
 */
@Slf4j
@Service
public class QuotaPackageCacheService {

    private static final String KEY_PREFIX = "computehub:quota:pkg:";
    private static final String NULL_MARKER = "__NULL__";

    private final QuotaRepository repository;
    private final QuotaCacheStore l2Cache;
    private final CompensationService compensationService;
    private final ObjectMapper objectMapper;
    private final ComputeHubProperties properties;

    private final Cache<Long, Optional<QuotaPackage>> l1Cache;
    private final ScheduledExecutorService delayedEvictor;

    public QuotaPackageCacheService(QuotaRepository repository,
                                    QuotaCacheStore l2Cache,
                                    CompensationService compensationService,
                                    ObjectMapper objectMapper,
                                    ComputeHubProperties properties) {
        this.repository = repository;
        this.l2Cache = l2Cache;
        this.compensationService = compensationService;
        this.objectMapper = objectMapper;
        this.properties = properties;
        this.l1Cache = Caffeine.newBuilder()
                .maximumSize(properties.getQuota().getL1MaxSize())
                .expireAfterWrite(Duration.ofSeconds(properties.getQuota().getL1TtlSeconds()))
                .recordStats()
                .build();
        this.delayedEvictor = Executors.newSingleThreadScheduledExecutor(r -> {
            Thread t = new Thread(r, "quota-delayed-double-delete");
            t.setDaemon(true);
            return t;
        });
    }

    public Optional<QuotaPackage> getPackage(Long packageId) {
        // 1. 查 L1 Caffeine 本地缓存
        Optional<QuotaPackage> l1Hit = l1Cache.getIfPresent(packageId);
        if (l1Hit != null) {
            return l1Hit;
        }

        String l2Key = KEY_PREFIX + packageId;
        // 2. 查 L2 Redis 分布式缓存
        Optional<String> l2Raw = l2Cache.get(l2Key);
        if (l2Raw.isPresent()) {
            String raw = l2Raw.get();
            if (NULL_MARKER.equals(raw)) {
                l1Cache.put(packageId, Optional.empty());
                return Optional.empty();
            }
            try {
                QuotaPackage pkg = objectMapper.readValue(raw, QuotaPackage.class);
                Optional<QuotaPackage> opt = Optional.of(pkg);
                l1Cache.put(packageId, opt);
                return opt;
            } catch (Exception e) {
                log.warn("Failed to deserialize L2 cache for key={}", l2Key, e);
            }
        }

        // 3. 回源 DB 并回填 L2 + L1（空结果写短 TTL 占位防穿透）
        Optional<QuotaPackage> fromDb = repository.findById(packageId);
        if (fromDb.isPresent()) {
            try {
                l2Cache.set(l2Key, objectMapper.writeValueAsString(fromDb.get()),
                        properties.getQuota().getL2TtlSeconds());
            } catch (Exception e) {
                log.warn("Failed to populate L2 cache for key={}", l2Key, e);
            }
            l1Cache.put(packageId, fromDb);
        } else {
            l2Cache.set(l2Key, NULL_MARKER, properties.getQuota().getL2NullTtlSeconds());
            l1Cache.put(packageId, Optional.empty());
        }
        return fromDb;
    }

    /**
     * 延迟双删更新流程：先删 L1/L2 -> 更新 DB -> 异步延迟二次删 L1/L2 并广播其他节点。
     */
    public void updatePackageWithDelayedDoubleDelete(QuotaPackage updated) {
        String l2Key = KEY_PREFIX + updated.getId();
        evictBothLevelsWithCompensation(updated.getId(), l2Key);
        repository.savePackage(updated);
        long delayMs = properties.getQuota().getDelayedDoubleDeleteMs();
        delayedEvictor.schedule(() -> evictBothLevelsWithCompensation(updated.getId(), l2Key),
                delayMs, TimeUnit.MILLISECONDS);
    }

    public void invalidateLocal(Long packageId) {
        l1Cache.invalidate(packageId);
    }

    public Map<String, Object> getCacheStats() {
        CacheStats stats = l1Cache.stats();
        return Map.of(
                "l1RequestCount", stats.requestCount(),
                "l1HitCount", stats.hitCount(),
                "l1MissCount", stats.missCount(),
                "l1HitRate", stats.hitRate(),
                "l1EvictionCount", stats.evictionCount()
        );
    }

    private void evictBothLevelsWithCompensation(Long packageId, String l2Key) {
        l1Cache.invalidate(packageId);
        try {
            l2Cache.delete(l2Key);
            l2Cache.publishEvict(properties.getQuota().getCacheEvictChannel(), String.valueOf(packageId));
        } catch (Exception e) {
            log.warn("L2 evict failed, enqueuing compensation task pkg={}", packageId, e);
            compensationService.enqueue("CACHE_EVICT", String.valueOf(packageId), l2Key, e.getMessage());
        }
    }
}
