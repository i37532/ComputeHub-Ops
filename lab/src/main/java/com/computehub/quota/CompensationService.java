package com.computehub.quota;

import com.computehub.config.ComputeHubProperties;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;

import java.util.*;
import java.util.concurrent.ConcurrentHashMap;

/**
 * 补偿任务中心：承接缓存删除失败、Kafka 落库失败、预扣回滚失败等异常事件，定时指数退避重试。
 */
@Slf4j
@Service
@RequiredArgsConstructor
public class CompensationService {

    private final ComputeHubProperties properties;
    private final ConcurrentHashMap<String, CompensationTask> tasks = new ConcurrentHashMap<>();

    public CompensationTask enqueue(String taskType, String bizKey, String payload, String error) {
        String id = UUID.randomUUID().toString();
        CompensationTask task = CompensationTask.builder()
                .id(id)
                .taskType(taskType)
                .bizKey(bizKey)
                .payload(payload)
                .status("PENDING")
                .retryCount(0)
                .nextRetryAtMs(System.currentTimeMillis())
                .lastError(error)
                .build();
        tasks.put(id, task);
        log.warn("Enqueued compensation task id={} type={} bizKey={}", id, taskType, bizKey);
        return task;
    }

    public int runPendingNow(QuotaCacheStore cacheStore) {
        int succeeded = 0;
        long now = System.currentTimeMillis();
        int maxRetries = properties.getQuota().getCompensationMaxRetries();
        for (CompensationTask task : tasks.values()) {
            if (!"PENDING".equals(task.getStatus()) || task.getNextRetryAtMs() > now) {
                continue;
            }
            try {
                if ("CACHE_EVICT".equals(task.getTaskType())) {
                    cacheStore.delete(task.getPayload());
                    cacheStore.publishEvict(properties.getQuota().getCacheEvictChannel(), task.getBizKey());
                }
                task.setStatus("DONE");
                succeeded++;
            } catch (Exception e) {
                int retries = task.getRetryCount() + 1;
                task.setRetryCount(retries);
                task.setLastError(e.getMessage());
                if (retries >= maxRetries) {
                    task.setStatus("DEAD");
                    log.error("Compensation task moved to DEAD id={} err={}", task.getId(), e.getMessage());
                } else {
                    task.setNextRetryAtMs(now + (1000L << retries));
                }
            }
        }
        return succeeded;
    }

    public List<CompensationTask> listTasks() {
        return new ArrayList<>(tasks.values());
    }

    public long countByStatus(String status) {
        return tasks.values().stream().filter(t -> status.equals(t.getStatus())).count();
    }

    public void clear() {
        tasks.clear();
    }
}

@Slf4j
@org.springframework.stereotype.Component
@RequiredArgsConstructor
class QuotaCompensationJob {

    private final CompensationService compensationService;
    private final QuotaCacheStore cacheStore;

    @Scheduled(fixedDelay = 30_000L)
    public void scheduledRetry() {
        int done = compensationService.runPendingNow(cacheStore);
        if (done > 0) {
            log.info("Compensation job completed {} tasks", done);
        }
    }
}
