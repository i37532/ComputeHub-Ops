package com.computehub.quota;

import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;

import java.math.BigDecimal;
import java.time.Instant;

@Data
@Builder
@NoArgsConstructor
@AllArgsConstructor
public class QuotaPackage {
    private Long id;
    private String code;
    private String name;
    private String resourceType; // GPU | TOKEN_PACK | RESERVED_INSTANCE
    private String region;
    private int totalStock;
    private int availableStock;
    private int perTenantLimit;
    private BigDecimal unitPrice;
    private String status; // ACTIVE | PAUSED | ENDED
    private int version;
    private Instant updatedAt;
}
