package com.computehub.quota;

import java.util.Optional;

public interface QuotaCacheStore {
    Optional<String> get(String key);
    void set(String key, String value, long ttlSeconds);
    void delete(String key);
    void publishEvict(String channel, String packageIdKey);
}
