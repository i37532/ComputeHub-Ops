package com.computehub.quota;

/**
 * 原子库存预扣门禁（对应 lua/quota_claim.lua）：
 * 0=成功 | 1=重复领取 | 2=库存不足 | 3=未预热
 */
public interface QuotaStockGate {
    void warmUpStock(Long packageId, int stock);
    int tryClaimAtomic(Long packageId, String tenantId);
    void rollbackClaim(Long packageId, String tenantId);
    int currentStock(Long packageId);
}
