package com.computehub.quota;

import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.stereotype.Component;

import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * memory/单测模式：严格等价复刻 quota_claim.lua 原子语义。
 */
@Component
@ConditionalOnProperty(name = "computehub.infra.mode", havingValue = "memory", matchIfMissing = true)
public class InMemoryQuotaStockGate implements QuotaStockGate {

    private final ConcurrentHashMap<Long, AtomicInteger> stocks = new ConcurrentHashMap<>();
    private final ConcurrentHashMap<Long, Set<String>> claimed = new ConcurrentHashMap<>();

    @Override
    public synchronized void warmUpStock(Long packageId, int stock) {
        stocks.put(packageId, new AtomicInteger(stock));
        claimed.put(packageId, ConcurrentHashMap.newKeySet());
    }

    @Override
    public synchronized int tryClaimAtomic(Long packageId, String tenantId) {
        AtomicInteger stock = stocks.get(packageId);
        if (stock == null) return 3;
        Set<String> set = claimed.computeIfAbsent(packageId, k -> ConcurrentHashMap.newKeySet());
        if (set.contains(tenantId)) return 1;
        if (stock.get() <= 0) return 2;
        stock.decrementAndGet();
        set.add(tenantId);
        return 0;
    }

    @Override
    public synchronized void rollbackClaim(Long packageId, String tenantId) {
        Set<String> set = claimed.get(packageId);
        if (set != null && set.remove(tenantId)) {
            AtomicInteger stock = stocks.get(packageId);
            if (stock != null) {
                stock.incrementAndGet();
            }
        }
    }

    @Override
    public int currentStock(Long packageId) {
        AtomicInteger s = stocks.get(packageId);
        return s == null ? -1 : s.get();
    }
}
