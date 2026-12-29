CREATE TABLE IF NOT EXISTS quota_package (
    id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    code VARCHAR(64) NOT NULL COMMENT '算力包唯一编码',
    name VARCHAR(128) NOT NULL COMMENT '算力包名称',
    resource_type VARCHAR(32) NOT NULL COMMENT 'GPU / TOKEN_PACK / RESERVED_INSTANCE',
    region VARCHAR(32) NOT NULL COMMENT '可用区 e.g. cn-beijing',
    total_stock INT NOT NULL DEFAULT 0 COMMENT '总发行库存',
    available_stock INT NOT NULL DEFAULT 0 COMMENT '可售库存',
    per_tenant_limit INT NOT NULL DEFAULT 1 COMMENT '单租户限领数量',
    unit_price DECIMAL(10, 2) NOT NULL DEFAULT 0.00 COMMENT '活动单价(元)',
    status VARCHAR(16) NOT NULL DEFAULT 'ACTIVE' COMMENT 'ACTIVE / PAUSED / ENDED',
    version INT NOT NULL DEFAULT 0 COMMENT '乐观锁版本号',
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_package_code (code),
    KEY idx_region_status (region, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='特惠算力配额包主表';

CREATE TABLE IF NOT EXISTS quota_claim_order (
    id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    order_no VARCHAR(64) NOT NULL COMMENT '抢领订单号',
    package_id BIGINT NOT NULL COMMENT '算力包ID',
    tenant_id VARCHAR(64) NOT NULL COMMENT '租户ID',
    quantity INT NOT NULL DEFAULT 1 COMMENT '领取份数',
    status VARCHAR(16) NOT NULL DEFAULT 'QUEUED' COMMENT 'QUEUED / CONFIRMED / CANCELLED',
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uk_order_no (order_no),
    UNIQUE KEY uk_pkg_tenant (package_id, tenant_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='算力包抢领订单表';
