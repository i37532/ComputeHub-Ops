package com.computehub.quota;

import jakarta.annotation.PostConstruct;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.stereotype.Repository;

import java.math.BigDecimal;
import java.time.Instant;
import java.util.Optional;
import java.util.concurrent.ConcurrentHashMap;

@Repository
@ConditionalOnProperty(name = "computehub.infra.mode", havingValue = "memory", matchIfMissing = true)
public class InMemoryQuotaRepository implements QuotaRepository {

    private final ConcurrentHashMap<Long, QuotaPackage> packages = new ConcurrentHashMap<>();
    private final ConcurrentHashMap<String, QuotaClaimOrder> ordersByNo = new ConcurrentHashMap<>();
    private final ConcurrentHashMap<String, String> pkgTenantUnique = new ConcurrentHashMap<>();

    @PostConstruct
    public void seed() {
        savePackage(QuotaPackage.builder().id(1001L).code("GPU-H20-BJ-FLASH").name("H20 96G 限时特惠包（北京）")
                .resourceType("GPU").region("cn-beijing").totalStock(100).availableStock(100).perTenantLimit(1)
                .unitPrice(new BigDecimal("199.00")).status("ACTIVE").version(0).updatedAt(Instant.now()).build());
        savePackage(QuotaPackage.builder().id(1002L).code("GPU-A100-SH-SPOT").name("A100 80G 抢占式算力包（上海）")
                .resourceType("GPU").region("cn-shanghai").totalStock(60).availableStock(60).perTenantLimit(1)
                .unitPrice(new BigDecimal("129.00")).status("ACTIVE").version(0).updatedAt(Instant.now()).build());
        savePackage(QuotaPackage.builder().id(1003L).code("TOK-DSV3-100M").name("DeepSeek-V3 1亿 Token 资源包")
                .resourceType("TOKEN_PACK").region("GLOBAL").totalStock(500).availableStock(500).perTenantLimit(1)
                .unitPrice(new BigDecimal("99.00")).status("ACTIVE").version(0).updatedAt(Instant.now()).build());
    }

    @Override
    public Optional<QuotaPackage> findById(Long packageId) {
        QuotaPackage pkg = packages.get(packageId);
        return Optional.ofNullable(pkg == null ? null : copy(pkg));
    }

    @Override
    public void savePackage(QuotaPackage pkg) {
        packages.put(pkg.getId(), copy(pkg));
    }

    @Override
    public synchronized boolean decrementStockAndInsertOrder(QuotaClaimEvent event) {
        String uniqKey = event.getPackageId() + ":" + event.getTenantId();
        if (pkgTenantUnique.containsKey(uniqKey)) {
            return false; // DB 唯一索引兜底幂等
        }
        QuotaPackage pkg = packages.get(event.getPackageId());
        if (pkg == null || pkg.getAvailableStock() < event.getQuantity()) {
            return false;
        }
        pkg.setAvailableStock(pkg.getAvailableStock() - event.getQuantity());
        pkg.setVersion(pkg.getVersion() + 1);
        pkg.setUpdatedAt(Instant.now());
        pkgTenantUnique.put(uniqKey, event.getOrderNo());
        ordersByNo.put(event.getOrderNo(), QuotaClaimOrder.builder()
                .orderNo(event.getOrderNo())
                .packageId(event.getPackageId())
                .tenantId(event.getTenantId())
                .quantity(event.getQuantity())
                .status("CONFIRMED")
                .createdAt(Instant.now())
                .build());
        return true;
    }

    @Override
    public Optional<QuotaClaimOrder> findOrderByNo(String orderNo) {
        return Optional.ofNullable(ordersByNo.get(orderNo));
    }

    @Override
    public int countOrdersByPackage(Long packageId) {
        return (int) ordersByNo.values().stream().filter(o -> packageId.equals(o.getPackageId())).count();
    }

    @Override
    public int countDistinctTenantsByPackage(Long packageId) {
        return (int) ordersByNo.values().stream()
                .filter(o -> packageId.equals(o.getPackageId()))
                .map(QuotaClaimOrder::getTenantId)
                .distinct()
                .count();
    }

    public void resetPackageStock(Long packageId, int stock) {
        ordersByNo.values().removeIf(o -> packageId.equals(o.getPackageId()));
        pkgTenantUnique.keySet().removeIf(k -> k.startsWith(packageId + ":"));
        QuotaPackage pkg = packages.get(packageId);
        if (pkg != null) {
            pkg.setTotalStock(stock);
            pkg.setAvailableStock(stock);
            pkg.setVersion(0);
            pkg.setUpdatedAt(Instant.now());
        }
    }

    private QuotaPackage copy(QuotaPackage p) {
        return QuotaPackage.builder()
                .id(p.getId()).code(p.getCode()).name(p.getName())
                .resourceType(p.getResourceType()).region(p.getRegion())
                .totalStock(p.getTotalStock()).availableStock(p.getAvailableStock())
                .perTenantLimit(p.getPerTenantLimit()).unitPrice(p.getUnitPrice())
                .status(p.getStatus()).version(p.getVersion()).updatedAt(p.getUpdatedAt())
                .build();
    }
}
