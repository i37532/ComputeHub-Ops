package com.computehub.quota;

import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.core.io.ClassPathResource;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.script.DefaultRedisScript;
import org.springframework.stereotype.Component;

import java.util.List;

/**
 * 生产/real 模式：加载并执行 resources/lua/quota_claim.lua，单线程原子完成库存校验、一人一单去重与扣减。
 */
@Component
@ConditionalOnProperty(name = "computehub.infra.mode", havingValue = "real")
public class RedisLuaQuotaStockGate implements QuotaStockGate {

    private static final String STOCK_PREFIX = "computehub:quota:stock:";
    private static final String CLAIMED_PREFIX = "computehub:quota:claimed:";

    private final StringRedisTemplate redisTemplate;
    private final DefaultRedisScript<Long> claimScript;

    public RedisLuaQuotaStockGate(StringRedisTemplate redisTemplate) {
        this.redisTemplate = redisTemplate;
        this.claimScript = new DefaultRedisScript<>();
        this.claimScript.setLocation(new ClassPathResource("lua/quota_claim.lua"));
        this.claimScript.setResultType(Long.class);
    }

    @Override
    public void warmUpStock(Long packageId, int stock) {
        redisTemplate.opsForValue().set(STOCK_PREFIX + packageId, String.valueOf(stock));
        redisTemplate.delete(CLAIMED_PREFIX + packageId);
    }

    @Override
    public int tryClaimAtomic(Long packageId, String tenantId) {
        Long code = redisTemplate.execute(
                claimScript,
                List.of(STOCK_PREFIX + packageId, CLAIMED_PREFIX + packageId),
                tenantId, "1");
        return code == null ? 3 : code.intValue();
    }

    @Override
    public void rollbackClaim(Long packageId, String tenantId) {
        Long removed = redisTemplate.opsForSet().remove(CLAIMED_PREFIX + packageId, tenantId);
        if (removed != null && removed > 0) {
            redisTemplate.opsForValue().increment(STOCK_PREFIX + packageId);
        }
    }

    @Override
    public int currentStock(Long packageId) {
        String val = redisTemplate.opsForValue().get(STOCK_PREFIX + packageId);
        return val == null ? -1 : Integer.parseInt(val);
    }
}
