package com.computehub.quota;

import java.util.Optional;

public interface QuotaRepository {
    Optional<QuotaPackage> findById(Long packageId);
    void savePackage(QuotaPackage pkg);
    boolean decrementStockAndInsertOrder(QuotaClaimEvent event);
    Optional<QuotaClaimOrder> findOrderByNo(String orderNo);
    int countOrdersByPackage(Long packageId);
    int countDistinctTenantsByPackage(Long packageId);
}
