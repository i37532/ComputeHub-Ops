-- 原子算力包抢领 Lua 脚本
-- KEYS[1]: stock key   (e.g. computehub:quota:stock:1001)
-- KEYS[2]: claimed key (e.g. computehub:quota:claimed:1001)
-- ARGV[1]: tenantId
-- ARGV[2]: limit per tenant (currently 1 for set-based deduplication, or hash count check)
-- Return codes:
--   0 = 抢领成功，已原子扣减库存并登记租户
--   1 = 重复领取（超过一人一单/一租户一单限制）
--   2 = 库存不足
--   3 = 活动库存尚未预热

if redis.call('EXISTS', KEYS[1]) == 0 then
    return 3
end

if redis.call('SISMEMBER', KEYS[2], ARGV[1]) == 1 then
    return 1
end

local stock = tonumber(redis.call('GET', KEYS[1]))
if stock == nil or stock <= 0 then
    return 2
end

redis.call('DECR', KEYS[1])
redis.call('SADD', KEYS[2], ARGV[1])
return 0
