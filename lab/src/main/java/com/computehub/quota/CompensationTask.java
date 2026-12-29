package com.computehub.quota;

import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;

@Data
@Builder
@NoArgsConstructor
@AllArgsConstructor
public class CompensationTask {
    private String id;
    private String taskType; // CACHE_EVICT | STOCK_ROLLBACK | ORDER_PERSIST
    private String bizKey;
    private String payload;
    private String status;   // PENDING | DONE | DEAD
    private int retryCount;
    private long nextRetryAtMs;
    private String lastError;
}
