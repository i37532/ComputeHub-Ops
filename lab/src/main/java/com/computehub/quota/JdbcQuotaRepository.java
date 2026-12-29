package com.computehub.quota;

import lombok.RequiredArgsConstructor;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Repository;
import org.springframework.transaction.annotation.Transactional;

import java.sql.ResultSet;
import java.sql.SQLException;
import java.util.List;
import java.util.Optional;

/**
 * 生产/real 模式：MySQL JDBC 实现，配合唯一索引 uk_pkg_tenant 与条件更新 available_stock >= quantity 兜底一致性。
 */
@Repository
@RequiredArgsConstructor
@ConditionalOnProperty(name = "computehub.infra.mode", havingValue = "real")
public class JdbcQuotaRepository implements QuotaRepository {

    private final JdbcTemplate jdbcTemplate;

    @Override
    public Optional<QuotaPackage> findById(Long packageId) {
        List<QuotaPackage> list = jdbcTemplate.query(
                "SELECT id, code, name, resource_type, region, total_stock, available_stock, per_tenant_limit, unit_price, status, version, updated_at FROM quota_package WHERE id = ?",
                (rs, i) -> mapPackage(rs), packageId);
        return list.stream().findFirst();
    }

    @Override
    public void savePackage(QuotaPackage pkg) {
        jdbcTemplate.update("""
                INSERT INTO quota_package (id, code, name, resource_type, region, total_stock, available_stock, per_tenant_limit, unit_price, status, version)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON DUPLICATE KEY UPDATE
                    name = VALUES(name),
                    unit_price = VALUES(unit_price),
                    available_stock = VALUES(available_stock),
                    status = VALUES(status),
                    version = version + 1
                """, pkg.getId(), pkg.getCode(), pkg.getName(), pkg.getResourceType(), pkg.getRegion(),
                pkg.getTotalStock(), pkg.getAvailableStock(), pkg.getPerTenantLimit(),
                pkg.getUnitPrice(), pkg.getStatus(), pkg.getVersion());
    }

    @Override
    @Transactional(rollbackFor = Exception.class)
    public boolean decrementStockAndInsertOrder(QuotaClaimEvent event) {
        int updated = jdbcTemplate.update(
                "UPDATE quota_package SET available_stock = available_stock - ?, version = version + 1 WHERE id = ? AND available_stock >= ?",
                event.getQuantity(), event.getPackageId(), event.getQuantity());
        if (updated == 0) {
            return false;
        }
        int inserted = jdbcTemplate.update(
                "INSERT IGNORE INTO quota_claim_order (order_no, package_id, tenant_id, quantity, status) VALUES (?, ?, ?, ?, 'CONFIRMED')",
                event.getOrderNo(), event.getPackageId(), event.getTenantId(), event.getQuantity());
        if (inserted == 0) {
            throw new IllegalStateException("Duplicate claim ignored for tenant=" + event.getTenantId());
        }
        return true;
    }

    @Override
    public Optional<QuotaClaimOrder> findOrderByNo(String orderNo) {
        List<QuotaClaimOrder> list = jdbcTemplate.query(
                "SELECT order_no, package_id, tenant_id, quantity, status, created_at FROM quota_claim_order WHERE order_no = ?",
                (rs, i) -> QuotaClaimOrder.builder()
                        .orderNo(rs.getString("order_no"))
                        .packageId(rs.getLong("package_id"))
                        .tenantId(rs.getString("tenant_id"))
                        .quantity(rs.getInt("quantity"))
                        .status(rs.getString("status"))
                        .createdAt(rs.getTimestamp("created_at").toInstant())
                        .build(), orderNo);
        return list.stream().findFirst();
    }

    @Override
    public int countOrdersByPackage(Long packageId) {
        Integer c = jdbcTemplate.queryForObject("SELECT COUNT(*) FROM quota_claim_order WHERE package_id = ?", Integer.class, packageId);
        return c == null ? 0 : c;
    }

    @Override
    public int countDistinctTenantsByPackage(Long packageId) {
        Integer c = jdbcTemplate.queryForObject("SELECT COUNT(DISTINCT tenant_id) FROM quota_claim_order WHERE package_id = ?", Integer.class, packageId);
        return c == null ? 0 : c;
    }

    private QuotaPackage mapPackage(ResultSet rs) throws SQLException {
        return QuotaPackage.builder()
                .id(rs.getLong("id"))
                .code(rs.getString("code"))
                .name(rs.getString("name"))
                .resourceType(rs.getString("resource_type"))
                .region(rs.getString("region"))
                .totalStock(rs.getInt("total_stock"))
                .availableStock(rs.getInt("available_stock"))
                .perTenantLimit(rs.getInt("per_tenant_limit"))
                .unitPrice(rs.getBigDecimal("unit_price"))
                .status(rs.getString("status"))
                .version(rs.getInt("version"))
                .updatedAt(rs.getTimestamp("updated_at").toInstant())
                .build();
    }
}
