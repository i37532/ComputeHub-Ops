package com.computehub.quota;

import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.stereotype.Service;

import java.util.Map;
import java.util.Optional;
import java.util.UUID;

/**
 * 高并发算力配额包抢领服务：
 * Redis + Lua 原子预扣与一租户一单校验 -> Kafka 异步削峰落库 -> 异常自动回滚库存或写补偿任务
 */
@Slf4j
@Service
@RequiredArgsConstructor
public class QuotaClaimService {

    private final QuotaStockGate stockGate;
    private final QuotaEventPublisher eventPublisher;
    private final QuotaRepository repository;
    private final CompensationService compensationService;

    public void warmUp(Long packageId, int stock) {
        stockGate.warmUpStock(packageId, stock);
    }

    public ClaimResult claim(Long packageId, String tenantId) {
        if (tenantId == null || tenantId.isBlank()) {
            return ClaimResult.rejected("INVALID_TENANT", "租户 ID 不能为空");
        }
        int code = stockGate.tryClaimAtomic(packageId, tenantId);
        if (code == 1) {
            return ClaimResult.rejected("DUPLICATE_CLAIM", "一租户一单：您已领取过该特惠算力包");
        }
        if (code == 2) {
            return ClaimResult.rejected("OUT_OF_STOCK", "当前算力包库存已抢光");
        }
        if (code == 3) {
            return ClaimResult.rejected("NOT_WARMED_UP", "活动库存尚未预热");
        }

        String orderNo = "CH-" + packageId + "-" + UUID.randomUUID().toString().substring(0, 8).toUpperCase();
        QuotaClaimEvent event = QuotaClaimEvent.builder()
                .orderNo(orderNo)
                .packageId(packageId)
                .tenantId(tenantId)
                .quantity(1)
                .timestampMs(System.currentTimeMillis())
                .build();

        try {
            eventPublisher.publishClaimEvent(event);
            return ClaimResult.builder()
                    .success(true)
                    .code("QUEUED")
                    .message("抢领成功，订单已异步提交落库")
                    .orderNo(orderNo)
                    .build();
        } catch (Exception e) {
            log.error("Publish claim event failed, rolling back stock pkg={} tenant={}", packageId, tenantId, e);
            stockGate.rollbackClaim(packageId, tenantId);
            compensationService.enqueue("STOCK_ROLLBACK", packageId + ":" + tenantId, orderNo, e.getMessage());
            return ClaimResult.rejected("ASYNC_SUBMIT_FAILED", "系统繁忙，预扣配额已自动回滚");
        }
    }

    public Optional<QuotaClaimOrder> getOrder(String orderNo) {
        return repository.findOrderByNo(orderNo);
    }

    public Map<String, Object> reconcileStock(Long packageId) {
        int redisStock = stockGate.currentStock(packageId);
        int dbStock = repository.findById(packageId).map(QuotaPackage::getAvailableStock).orElse(-1);
        int orderCount = repository.countOrdersByPackage(packageId);
        int distinctTenants = repository.countDistinctTenantsByPackage(packageId);
        return Map.of(
                "packageId", packageId,
                "redisStock", redisStock,
                "dbAvailableStock", dbStock,
                "orderCount", orderCount,
                "distinctTenants", distinctTenants,
                "consistent", redisStock == dbStock && orderCount == distinctTenants
        );
    }

    @Data
    @Builder
    @NoArgsConstructor
    @AllArgsConstructor
    public static class ClaimResult {
        private boolean success;
        private String code;
        private String message;
        private String orderNo;

        public static ClaimResult rejected(String code, String message) {
            return ClaimResult.builder().success(false).code(code).message(message).build();
        }
    }
}
