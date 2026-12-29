package com.computehub.quota;

public interface QuotaEventPublisher {
    void publishClaimEvent(QuotaClaimEvent event);
}
