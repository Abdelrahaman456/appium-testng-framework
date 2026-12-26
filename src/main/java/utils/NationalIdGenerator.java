package utils;

import java.util.concurrent.atomic.AtomicInteger;

public class NationalIdGenerator {

    private static final AtomicInteger COUNTER = new AtomicInteger(0);
    private static long lastSuffix = -1;

    /**
     * Generates a unique, monotonically incremented National ID per test.
     * Prefix is loaded from the active environment config (uat.properties / prod.properties).
     * Format: [env prefix] + 4-digit suffix (timestamp + monotonic counter).
     * UAT  example: 1354547891
     * PROD example: approved PROD National ID from prod.properties
     */
    public static synchronized String getNextNationalId() {
        if (TestConfig.isProd()) {
            String prodId = TestConfig.nationalId();
            System.out.println("[NationalIdGenerator][PROD] Using approved PROD National ID: " + prodId);
            return prodId;
        }
        String prefix = TestConfig.nationalIdPrefix();
        long shardOffset = Integer.getInteger("shard.id", 0) * 1000L;
        long suffix = (System.currentTimeMillis() + shardOffset + COUNTER.incrementAndGet()) % 10000;
        if (suffix == lastSuffix) {
            suffix = (suffix + 1) % 10000;
        }
        lastSuffix = suffix;
        String lastFourDigits = String.format("%04d", suffix);
        String nationalId = prefix + lastFourDigits;
        System.out.println("[NationalIdGenerator][" + TestConfig.appEnvName() + "] Generated National ID: " + nationalId);
        return nationalId;
    }
}
