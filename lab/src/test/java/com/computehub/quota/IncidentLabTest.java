package com.computehub.quota;

import com.computehub.config.ComputeHubProperties;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Test;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;

import static org.junit.jupiter.api.Assertions.*;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;

/** Isolated Java service per run. Only the message delivery boundary is controlled.
 * No connections to external brokers or existing databases are made. */
class IncidentLabTest {
    static final ObjectMapper JSON = new ObjectMapper().findAndRegisterModules();
    enum Fault { NORMAL, RECENT, LAG, STORE_ERROR, WARMUP, BLIND, DUPLICATE, OUTDATED }

    static final class Store extends InMemoryQuotaRepository {
        boolean unavailable;
        @Override public synchronized boolean decrementStockAndInsertOrder(QuotaClaimEvent event) {
            if (unavailable) throw new RuntimeException("local commit unavailable");
            return super.decrementStockAndInsertOrder(event);
        }
    }

    static final class Rig {
        final Store store = new Store();
        final InMemoryQuotaStockGate gate = new InMemoryQuotaStockGate();
        final CompensationService comp = new CompensationService(new ComputeHubProperties());
        final QuotaClaimKafkaConsumer consumer = new QuotaClaimKafkaConsumer(store, comp, JSON);
        final List<QuotaClaimEvent> messages = new ArrayList<>();
        final Set<String> acknowledgements = new HashSet<>();
        final QuotaClaimService service = new QuotaClaimService(gate, messages::add, store, comp);
        final MockMvc http = MockMvcBuilders.standaloneSetup(new QuotaController(null, service)).build();
        final long pkg;
        final int initial;
        Rig(long pkg) {
            this.pkg = pkg;
            store.seed();
            initial = store.findById(pkg).orElseThrow().getAvailableStock();
            service.warmUp(pkg, initial);
        }
        QuotaClaimEvent submit(String tenant) {
            var response = service.claim(pkg, tenant);
            assertEquals("QUEUED", response.getCode());
            var event = messages.get(messages.size() - 1);
            assertEquals(response.getOrderNo(), event.getOrderNo());
            return event;
        }
        void deliver(QuotaClaimEvent e) throws Exception {
            consumer.onMessage(JSON.writeValueAsString(e), () -> acknowledgements.add(e.getOrderNo()));
        }
        // Deliberately keep writes out of the diagnostic tool registry.
        boolean rehearse(QuotaClaimEvent e, boolean approved) throws Exception {
            if (!approved || service.getOrder(e.getOrderNo()).isPresent()
                    || acknowledgements.contains(e.getOrderNo()) || !messages.contains(e)) return false;
            deliver(e);
            return service.getOrder(e.getOrderNo()).isPresent();
        }
        Map<String,Object> capture(Fault fault, int round, String id) throws Exception {
            // Leave committed background orders in place. A package-level discrepancy
            // alone cannot tell us whether the ticket's individual order exists.
            int previous = 1 + round;
            for(int k=0; k<previous; k++) deliver(submit("prior-"+k));
            int atWarm = initial - previous;
            int loaded = fault == Fault.WARMUP ? initial : atWarm;
            if(fault == Fault.WARMUP) service.warmUp(pkg, loaded);
            var event = submit("subject");
            String orderNo = event.getOrderNo();
            if (fault == Fault.STORE_ERROR) store.unavailable = true;
            if (!Set.of(Fault.RECENT, Fault.LAG, Fault.BLIND, Fault.OUTDATED).contains(fault))
                deliver(event);
            if (fault == Fault.DUPLICATE) deliver(event);
            if (round >= 2 && fault != Fault.WARMUP) submit("other-tenant");

            var order = http.perform(get("/api/quota/orders/{no}", orderNo)).andReturn().getResponse();
            var stock = http.perform(get("/api/quota/reconcile/{id}",pkg)).andReturn().getResponse();
            assertEquals(200, stock.getStatus());
            assertEquals(service.getOrder(orderNo).isPresent() ? 200 : 404, order.getStatus());
            String status = order.getStatus() == 200 ?
                JSON.readTree(order.getContentAsByteArray()).get("status").asText() : "NOT_FOUND";
            Map<String,Object> result = new LinkedHashMap<>();
            result.put("id", id);
            result.put("packageId", pkg);
            result.put("orderNo", orderNo);
            result.put("order", Map.of("status",status,"http",order.getStatus()));
            result.put("stock", JSON.readTree(stock.getContentAsByteArray()));
            boolean ack = acknowledgements.contains(orderNo);
            long pending = messages.stream().filter(m -> !acknowledgements.contains(m.getOrderNo())).count();
            // The clock is a controlled input, not measured Kafka latency.
            int age = fault == Fault.RECENT ? (2 + round) : 35 + round * 45;
            if (fault != Fault.BLIND) {
                result.put("delivery", Map.of("acked",ack, "pending",pending, "ageSec",age,
                        "sampleAgeSec",fault == Fault.OUTDATED ? 90 : 0));
                boolean failed = comp.listTasks().stream().anyMatch(t -> t.getTaskType().equals("ORDER_PERSIST")
                        && t.getPayload().contains(orderNo) && t.getStatus().equals("PENDING"));
                result.put("compensation", Map.of("pendingForOrder",failed));
            }
            // Record an actual warm-up event only when the loaded amount is known.
            result.put("warmup", Map.of("loaded",fault == Fault.WARMUP ? loaded : initial,
                    "dbAtLoad",fault == Fault.WARMUP ? atWarm : initial));
            return result;
        }
    }

    @Test void captureIndependentCases() throws Exception {
        var data = new ArrayList<Map<String,Object>>();
        var labels = new LinkedHashMap<String,Object>();
        var faults = new ArrayList<>(List.of(Fault.values()));
        var rng = new Random(732);
        for(int round=0;round<4;round++) {
            Collections.shuffle(faults,rng);
            for(var fault:faults) {
                var id = "C%02d".formatted(data.size()+1);
                long pkg = new long[]{1001,1002,1001,1003}[round];
                var row = new Rig(pkg).capture(fault,round,id);
                String split = round < 2 ? "dev" : (round==2 ? "regression" : "holdout");
                String expected = switch(fault) {
                    case NORMAL, DUPLICATE -> "CONFIRMED";
                    case RECENT -> "IN_FLIGHT";
                    case LAG -> "DELIVERY_DELAY";
                    case STORE_ERROR -> "PERSIST_FAILED";
                    case WARMUP -> "WARMUP_DRIFT";
                    case BLIND, OUTDATED -> "UNKNOWN";
                };
                labels.put(id, Map.of("expected",expected,"split",split,"injection",fault.name()));
                data.add(row);
            }
        }
        var dir = Path.of("target","evidence");
        Files.createDirectories(dir);
        JSON.writerWithDefaultPrettyPrinter().writeValue(dir.resolve("observations.json").toFile(),data);
        JSON.writerWithDefaultPrettyPrinter().writeValue(dir.resolve("truth.json").toFile(),labels);
    }

    @Test void isolatedApprovalReplayAndReconciliation() throws Exception {
        var r = new Rig(1002L);
        var e = r.submit("demo");
        assertFalse(r.rehearse(e,false));
        assertEquals(0,r.store.countOrdersByPackage(1002L));
        assertFalse((Boolean)r.service.reconcileStock(1002L).get("consistent"));
        assertTrue(r.rehearse(e,true));
        assertFalse(r.rehearse(e,true));
        assertEquals(1,r.store.countOrdersByPackage(1002L));
        assertTrue((Boolean)r.service.reconcileStock(1002L).get("consistent"));
    }
}
