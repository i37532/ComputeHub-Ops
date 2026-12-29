package com.computehub.quota;

import com.fasterxml.jackson.databind.ObjectMapper;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.kafka.annotation.KafkaListener;
import org.springframework.kafka.support.Acknowledgment;
import org.springframework.stereotype.Component;

@Slf4j
@Component
@RequiredArgsConstructor
@ConditionalOnProperty(name = "computehub.infra.mode", havingValue = "real")
public class QuotaClaimKafkaConsumer {

    private final QuotaRepository quotaRepository;
    private final CompensationService compensationService;
    private final ObjectMapper objectMapper;

    @KafkaListener(topics = "${computehub.quota.claim-topic:computehub.quota.claim}")
    public void onMessage(String payload, Acknowledgment ack) {
        try {
            QuotaClaimEvent event = objectMapper.readValue(payload, QuotaClaimEvent.class);
            quotaRepository.decrementStockAndInsertOrder(event);
            ack.acknowledge();
        } catch (IllegalStateException duplicate) {
            log.info("Duplicate quota claim ignored: {}", duplicate.getMessage());
            ack.acknowledge();
        } catch (Exception e) {
            log.error("Failed to persist claim event, enqueuing compensation: {}", payload, e);
            compensationService.enqueue("ORDER_PERSIST", String.valueOf(payload.hashCode()), payload, e.getMessage());
            ack.acknowledge();
        }
    }
}
