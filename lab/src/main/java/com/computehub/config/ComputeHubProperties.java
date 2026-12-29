package com.computehub.config;

import lombok.Data;
import org.springframework.boot.context.properties.ConfigurationProperties;

@Data
@ConfigurationProperties(prefix = "computehub")
public class ComputeHubProperties {

    private Infra infra = new Infra();
    private Agent agent = new Agent();
    private Memory memory = new Memory();
    private ToolRouter toolRouter = new ToolRouter();
    private Rag rag = new Rag();
    private Quota quota = new Quota();
    private PgVector pgvector = new PgVector();

    @Data
    public static class Infra {
        private String mode = "memory";
    }

    @Data
    public static class Agent {
        private int maxSteps = 8;
        private long toolTimeoutMs = 20_000L;
        private int toolMaxRetries = 2;
        private long toolRetryBaseDelayMs = 200L;
        private int circuitFailureThreshold = 3;
        private long circuitOpenDurationMs = 60_000L;
    }

    @Data
    public static class Memory {
        private int windowSize = 6;
        private int compressThreshold = 8;
        private int compressTokenThreshold = 900;
    }

    @Data
    public static class ToolRouter {
        private int defaultTopK = 4;
        private int rrfK = 60;
    }

    @Data
    public static class Rag {
        private int defaultTopK = 5;
        private int rrfK = 40;
    }

    @Data
    public static class Quota {
        private int l1MaxSize = 2000;
        private int l1TtlSeconds = 30;
        private int l2TtlSeconds = 300;
        private int l2NullTtlSeconds = 60;
        private long delayedDoubleDeleteMs = 500L;
        private String cacheEvictChannel = "computehub:cache:evict";
        private String claimTopic = "computehub.quota.claim";
        private int compensationMaxRetries = 3;
    }

    @Data
    public static class PgVector {
        private String jdbcUrl;
        private String username;
        private String password;
    }
}
