package com.computehub.quota;

import lombok.Data;
import lombok.RequiredArgsConstructor;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;

import java.math.BigDecimal;
import java.util.Map;

@RestController
@RequestMapping("/api/quota")
@RequiredArgsConstructor
public class QuotaController {

    private final QuotaPackageCacheService cacheService;
    private final QuotaClaimService claimService;

    @GetMapping("/packages/{packageId}")
    public ResponseEntity<QuotaPackage> getPackage(@PathVariable Long packageId) {
        return cacheService.getPackage(packageId)
                .map(ResponseEntity::ok)
                .orElse(ResponseEntity.notFound().build());
    }

    @PostMapping("/packages/{packageId}/warmup")
    public Map<String, Object> warmUp(@PathVariable Long packageId, @RequestParam int stock) {
        claimService.warmUp(packageId, stock);
        return Map.of("packageId", packageId, "warmedStock", stock);
    }

    @PostMapping("/packages/{packageId}/claim")
    public QuotaClaimService.ClaimResult claim(@PathVariable Long packageId, @RequestBody ClaimRequest req) {
        return claimService.claim(packageId, req.getTenantId());
    }

    @PutMapping("/packages/{packageId}")
    public ResponseEntity<QuotaPackage> updatePackage(@PathVariable Long packageId, @RequestBody UpdateRequest req) {
        return cacheService.getPackage(packageId).map(existing -> {
            if (req.getName() != null) existing.setName(req.getName());
            if (req.getUnitPrice() != null) existing.setUnitPrice(req.getUnitPrice());
            if (req.getStatus() != null) existing.setStatus(req.getStatus());
            cacheService.updatePackageWithDelayedDoubleDelete(existing);
            return ResponseEntity.ok(existing);
        }).orElse(ResponseEntity.notFound().build());
    }

    @GetMapping("/orders/{orderNo}")
    public ResponseEntity<QuotaClaimOrder> getOrder(@PathVariable String orderNo) {
        return claimService.getOrder(orderNo)
                .map(ResponseEntity::ok)
                .orElse(ResponseEntity.notFound().build());
    }

    @GetMapping("/reconcile/{packageId}")
    public Map<String, Object> reconcile(@PathVariable Long packageId) {
        return claimService.reconcileStock(packageId);
    }

    @GetMapping("/metrics/cache")
    public Map<String, Object> cacheMetrics() {
        return cacheService.getCacheStats();
    }

    @Data
    public static class ClaimRequest {
        private String tenantId;
    }

    @Data
    public static class UpdateRequest {
        private String name;
        private BigDecimal unitPrice;
        private String status;
    }
}
