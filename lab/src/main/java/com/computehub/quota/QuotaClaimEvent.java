package com.computehub.quota;

import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;

@Data
@Builder
@NoArgsConstructor
@AllArgsConstructor
public class QuotaClaimEvent {
    private String orderNo;
    private Long packageId;
    private String tenantId;
    private int quantity;
    private long timestampMs;
}
