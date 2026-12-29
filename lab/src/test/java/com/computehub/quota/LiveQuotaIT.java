package com.computehub.quota;

import com.computehub.config.ComputeHubProperties;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.sun.net.httpserver.HttpServer;
import org.apache.kafka.clients.admin.Admin;
import org.apache.kafka.clients.admin.NewTopic;
import org.apache.kafka.clients.consumer.*;
import org.apache.kafka.clients.producer.*;
import org.apache.kafka.common.TopicPartition;
import org.apache.kafka.common.serialization.*;
import org.junit.jupiter.api.Test;
import org.springframework.core.io.ClassPathResource;
import org.springframework.data.redis.connection.lettuce.LettuceConnectionFactory;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.*;
import org.springframework.jdbc.datasource.init.ResourceDatabasePopulator;
import org.springframework.transaction.support.TransactionTemplate;

import java.net.InetSocketAddress;
import java.nio.file.*;
import java.time.*;
import java.util.*;
import java.util.concurrent.*;
import java.util.concurrent.atomic.AtomicInteger;
import static org.junit.jupiter.api.Assertions.*;

/** Opt-in only. Maven Surefire does not discover *IT during regular tests. */
class LiveQuotaIT {
    private static final ObjectMapper JSON = new ObjectMapper();
    private static final String BROKER="127.0.0.1:29094";
    private static final String TOPIC="ops-claims", GROUP="ops-ledger";
    private final Map<String,Incident> incidents=new LinkedHashMap<>();
    private final boolean expanded = "fifth".equals(System.getenv("OPS_LAB_SUITE"));
    private final Set<String> hiddenRepair = new HashSet<>();
    private final AtomicInteger calls = new AtomicInteger();
    private JdbcTemplate db;
    private StringRedisTemplate redis;
    private QuotaClaimService claims;
    private QuotaClaimKafkaConsumer listener;
    private CompensationService compensation;
    private Admin admin;
    private KafkaProducer<String,String> producer;
    private KafkaConsumer<String,String> consumer;
    private RecordMetadata latest;

    private record Incident(long pkg,String order,TopicPartition partition,
                            long offset,long atMs,long cutMs,int sampleAge,boolean blind) {}

    private void connect(String password, LettuceConnectionFactory factory) {
        var ds=new DriverManagerDataSource(
            "jdbc:mysql://127.0.0.1:23316/ops_lab?sslMode=DISABLED&allowPublicKeyRetrieval=true&connectTimeout=4000&socketTimeout=6000",
            "ops_runner",password);
        db=new JdbcTemplate(ds);
        assertEquals("ops_lab",db.queryForObject("SELECT DATABASE()",String.class));
        new ResourceDatabasePopulator(new ClassPathResource("quota.sql")).execute(ds);
        assertEquals(0,db.queryForObject("select count(*) from quota_package",Integer.class));
        db.execute("create table pending_repair (order_no varchar(64) primary key)");
        // A real SQL error after inventory decrement tests transaction rollback, not a fake error code.
        db.execute("CREATE TRIGGER ops_reject BEFORE INSERT ON quota_claim_order FOR EACH ROW "+
                   "BEGIN IF NEW.tenant_id = 'lab-reject' THEN SIGNAL SQLSTATE '45000' "+
                   "SET MESSAGE_TEXT = 'lab rejection'; END IF; END");
        var transaction=new TransactionTemplate(new DataSourceTransactionManager(ds));
        var repo=new JdbcQuotaRepository(db){
            @Override public boolean decrementStockAndInsertOrder(QuotaClaimEvent e) {
                return Boolean.TRUE.equals(transaction.execute(s -> super.decrementStockAndInsertOrder(e)));
            }
        };
        factory.afterPropertiesSet();
        redis=new StringRedisTemplate(factory);
        assertNull(redis.opsForValue().get("ops:boot"));
        redis.opsForValue().set("ops:boot","ok");
        var stock=new RedisLuaQuotaStockGate(redis);
        compensation=new CompensationService(new ComputeHubProperties());
        listener=new QuotaClaimKafkaConsumer(repo,compensation,JSON);
        claims=new QuotaClaimService(stock,event -> {
            try {
                // Each scenario gets its own partition so one backlog cannot contaminate the next.
                latest=producer.send(new ProducerRecord<>(TOPIC,Math.toIntExact(event.getPackageId()-5000),
                       event.getOrderNo(),JSON.writeValueAsString(event))).get(10,TimeUnit.SECONDS);
            } catch (Exception e) { throw new IllegalStateException(e); }
        },repo,compensation);
    }

    private void consume(TopicPartition tp,int count,String orderNo) throws Exception {
        consumer.assign(List.of(tp));
        // Earlier tenants on a held-out partition were consumed in their own transactions.
        consumer.seek(tp,latest.offset());
        int processed=0;
        long deadline=System.nanoTime()+TimeUnit.SECONDS.toNanos(20);
        while(processed<count && System.nanoTime()<deadline) {
            for(var r:consumer.poll(Duration.ofMillis(500))) {
                assertEquals(orderNo,r.key());
                listener.onMessage(r.value(),() -> consumer.commitSync(
                     Map.of(tp,new OffsetAndMetadata(r.offset()+1)),Duration.ofSeconds(8)));
                processed++;
            }
        }
        assertEquals(count,processed);
        for (var task:compensation.listTasks()) {
            if(task.getTaskType().equals("ORDER_PERSIST") &&
               JSON.readTree(task.getPayload()).path("orderNo").asText().equals(orderNo))
                db.update("INSERT INTO pending_repair VALUES (?)",orderNo);
        }
    }

    private void create(String id,int partition,boolean delayed,boolean fail,boolean repeat,
                        boolean preloadError,boolean blind,boolean expired) throws Exception {
        create(id,partition,delayed,fail,repeat,blind,expired,100,preloadError?1:0,0,0);
    }

    private void create(String id,int partition,boolean delayed,boolean fail,boolean repeat,
                        boolean blind,boolean expired,int capacity,int surplus,int background,int tail)
            throws Exception {
        long pkg=5000L+partition;
        db.update("INSERT INTO quota_package(id,code,name,resource_type,region,total_stock,available_stock,unit_price) "+
                  "VALUES(?,?,?,'GPU','lab',?,?,0)",pkg,"LAB-"+pkg,"Synthetic",capacity,capacity);
        int before=Objects.requireNonNull(db.queryForObject("SELECT available_stock FROM quota_package WHERE id=?",
                             Integer.class,pkg));
        int loaded=before+surplus;
        claims.warmUp(pkg,loaded);
        redis.opsForValue().set("ops:warm:"+pkg,JSON.writeValueAsString(Map.of("loaded",loaded,"dbAtLoad",before)));
        var tp=new TopicPartition(TOPIC,partition);
        for(int j=0;j<background;j++){
            var prior=claims.claim(pkg,"prior-"+j);
            assertEquals("QUEUED",prior.getCode());
            consume(tp,1,prior.getOrderNo());
        }
        String tenant=fail?"lab-reject":"test";
        var reply=claims.claim(pkg,tenant);
        assertEquals("QUEUED",reply.getCode());
        assertEquals("DUPLICATE_CLAIM",claims.claim(pkg,tenant).getCode());
        String orderNo=reply.getOrderNo();
        var first=latest;
        if(repeat) {
            var duplicate = QuotaClaimEvent.builder().packageId(pkg).orderNo(orderNo)
                    .tenantId(tenant).timestampMs(first.timestamp()).quantity(1).build();
            producer.send(new ProducerRecord<>(TOPIC,partition,orderNo,
                JSON.writeValueAsString(duplicate))).get(10,TimeUnit.SECONDS);
        }
        if(!delayed) consume(tp,repeat?2:1,orderNo);
        for(int j=0;j<tail;j++) assertEquals("QUEUED",claims.claim(pkg,"tail-"+j).getCode());
        var check=claims.reconcileStock(pkg);
        int persisted = background+((delayed || fail)?0:1);
        assertEquals(loaded-background-1-tail,check.get("redisStock"));
        assertEquals(capacity-persisted,check.get("dbAvailableStock"));
        assertEquals(persisted,check.get("orderCount"));
        assertEquals(fail,repairPending(orderNo));
        incidents.put(id,new Incident(pkg,orderNo,tp,first.offset(),first.timestamp(),System.currentTimeMillis(),
                                      expired?-1:0,blind));
    }

    private record CaseSpec(String id, int capacity, int surplus, int prior, String mode,
                            int tail, int age, int sample, boolean hideRepair) {}

    private void heldOut() throws Exception {
        // These records were defined after policy freeze. They do not contain expected answers.
        CaseSpec[] specs=JSON.readValue(new ClassPathResource("held-out.json").getInputStream(),CaseSpec[].class);
        assertEquals(12,specs.length);
        int partition=8;
        long latestCut=0;
        for(var s:specs) {
            assertTrue(s.id().matches("H(0[1-9]|1[0-2])") && !incidents.containsKey(s.id()));
            assertTrue(Set.of("queued","normal","duplicate","rollback").contains(s.mode()));
            create(s.id(),partition++,s.mode().equals("queued"),s.mode().equals("rollback"),
                   s.mode().equals("duplicate"),false,false,s.capacity(),s.surplus(),s.prior(),s.tail());
            Incident e=incidents.get(s.id());
            if(s.hideRepair()) hiddenRepair.add(e.order());
            // Cases have independent reference instants. Wait until all cutoffs are real.
            long cut=e.atMs()+s.age()*1000L;
            assertTrue(e.cutMs()<=cut && s.sample()<=s.age());
            incidents.put(s.id(),new Incident(e.pkg(),e.order(),e.partition(),e.offset(),e.atMs(),
                                              cut,s.sample(),false));
            latestCut=Math.max(latestCut,cut);
        }
        long wait=latestCut-System.currentTimeMillis();
        if(wait>0) Thread.sleep(wait);
    }

    private boolean repairPending(String orderNo) {
        return db.queryForObject("SELECT count(*) FROM pending_repair WHERE order_no=?", Integer.class, orderNo)>0;
    }

    private void freeze() throws Exception {
        long waitMs=32000-(System.currentTimeMillis()-incidents.get("R03").atMs());
        if(waitMs>0) Thread.sleep(waitMs);
        // Create the fresh in-flight ticket last. Both models use the same event-time reference.
        create("R07",6,true,false,false,false,false,false);
        long cut=System.currentTimeMillis();
        incidents.replaceAll((id,e) -> {
            int sampleAge=e.sampleAge()<0 ? (int)((cut-e.cutMs())/1000) : 0;
            return new Incident(e.pkg(),e.order(),e.partition(),e.offset(),e.atMs(),cut,sampleAge,e.blind());
        });
        assertTrue(incidents.get("R08").sampleAge()>10);
        assertTrue((cut-incidents.get("R03").atMs())/1000>30);
        assertTrue((cut-incidents.get("R07").atMs())/1000<=30);
    }

    private Object read(Incident e,String field) throws Exception {
        return switch(field) {
            case "order" -> claims.getOrder(e.order()).map(x -> Map.<String,Object>of("http",200,"status",x.getStatus()))
                    .orElse(Map.of("http",404,"status","NOT_FOUND"));
            case "stock" -> {
                var facts=new HashMap<>(claims.reconcileStock(e.pkg()));
                facts.remove("packageId");
                yield facts;
            }
            case "warmup" -> JSON.readTree(redis.opsForValue().get("ops:warm:"+e.pkg()));
            case "compensation" -> e.blind() || hiddenRepair.contains(e.order())?
                    Map.of("unavailable",true):Map.of("pendingForOrder",repairPending(e.order()));
            case "delivery" -> {
                if(e.blind()) yield Map.of("unavailable",true);
                var tp=e.partition();
                var committed=admin.listConsumerGroupOffsets(GROUP).partitionsToOffsetAndMetadata()
                        .get(5,TimeUnit.SECONDS).get(tp);
                long next=committed==null?0:committed.offset();
                long end=admin.listOffsets(Map.of(tp,org.apache.kafka.clients.admin.OffsetSpec.latest()))
                        .all().get(5,TimeUnit.SECONDS).get(tp).offset();
                yield Map.of("acked",next>e.offset(),"pending",end-next,
                             "ageSec",Math.max(0,(e.cutMs()-e.atMs())/1000),
                             "sampleAgeSec",e.sampleAge());
            }
            default -> throw new IllegalArgumentException("Unknown probe");
        };
    }

    @Test void bridge() throws Exception {
        String session=System.getenv("OPS_LAB_SESSION");
        assertTrue(session!=null && session.matches("[0-9a-f]{32}"));
        Path runs=Path.of("..","runs").toAbsolutePath().normalize(), ctl=runs.resolve(session);
        assertTrue(Files.isDirectory(ctl));
        var factory=new LettuceConnectionFactory("127.0.0.1",26379);
        var server=HttpServer.create(new InetSocketAddress("127.0.0.1",18975),8);
        try (var a=Admin.create(Map.of("bootstrap.servers",BROKER));
             var p=new KafkaProducer<String,String>(Map.of("bootstrap.servers",BROKER,"acks","all",
                     "max.block.ms",10000),new StringSerializer(),new StringSerializer());
             var c=new KafkaConsumer<String,String>(Map.of("bootstrap.servers",BROKER,"group.id",GROUP,
                     "enable.auto.commit",false,"auto.offset.reset","earliest"),new StringDeserializer(),new StringDeserializer())) {
            admin=a; producer=p; consumer=c;
            connect(Objects.requireNonNull(System.getenv("OPS_LAB_PASSWORD")),factory);
            a.createTopics(List.of(new NewTopic(TOPIC,expanded?20:8,(short)1))).all().get(20,TimeUnit.SECONDS);
            create("R03",2,true,false,false,false,false,false);
            create("R08",7,true,false,false,false,false,true);
            create("R01",0,false,false,true,false,false,false);
            create("R02",1,false,true,false,false,false,false);
            create("R04",3,false,false,false,false,false,false);
            create("R05",4,true,false,false,false,true,false);
            create("R06",5,false,false,false,true,false,false);
            freeze();
            if(expanded) heldOut();
            var reference=new TreeMap<String,Object>();
            for(var item:incidents.entrySet()){
                var row=new TreeMap<String,Object>();
                for(var field:List.of("order","stock","delivery","compensation","warmup"))
                    row.put(field,read(item.getValue(),field));
                reference.put(item.getKey(),row);
            }
            JSON.writeValue(ctl.resolve("reference.json").toFile(),reference);
            server.createContext("/probe/",x -> {
                try(x) {
                    String path=x.getRequestURI().getPath();
                    if (!"GET".equals(x.getRequestMethod()) ||
                        !path.matches("/probe/(R0[1-8]|H0[1-9]|H1[0-2])/(order|stock|delivery|compensation|warmup)")) {
                        x.sendResponseHeaders(404,-1);return;
                    }
                    var parts=path.split("/");
                    if(!incidents.containsKey(parts[2])) {x.sendResponseHeaders(404,-1);return;}
                    byte[] result;
                    try { result=JSON.writeValueAsBytes(read(incidents.get(parts[2]),parts[3])); }
                    catch(Exception ex){x.sendResponseHeaders(503,-1);return;}
                    calls.incrementAndGet();
                    x.getResponseHeaders().set("Content-Type","application/json");
                    x.sendResponseHeaders(200,result.length);
                    x.getResponseBody().write(result);
                }
            });
            server.start();
            JSON.writeValue(runs.resolve("active.json").toFile(),Map.of("session",session));
            System.out.println("LIVE_READY: "+incidents.size()+" tickets on 127.0.0.1:18975");
            long until=System.nanoTime()+TimeUnit.MINUTES.toNanos(45);
            while(!Files.exists(ctl.resolve("finish")) && System.nanoTime()<until) Thread.sleep(500);
            System.out.println("Verified probe responses: "+calls.get());
            for (var item:incidents.entrySet()) {
                var row=new TreeMap<String,Object>();
                for(var field:List.of("order","stock","delivery","compensation","warmup"))
                    row.put(field,read(item.getValue(),field));
                assertEquals(JSON.valueToTree(reference.get(item.getKey())),JSON.valueToTree(row));
            }
        } finally {server.stop(0);factory.destroy();}
    }
}
