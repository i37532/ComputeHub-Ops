package com.computehub.quota;

import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;

import java.time.Instant;

@Data
@Builder
@NoArgsConstructor
@AllArgsConstructor
public class QuotaClaimOrder {
    private String orderNo;
    private Long packageId;
    private String tenantId;
    private int quantity;
    private String status; // QUEUED | CONFIRMED | CANCELLED
    private Instant createdAt;
}
