package utils;

import java.util.concurrent.atomic.AtomicInteger;

public class SequenceNumberGenerator {

    private static final AtomicInteger SEQ_COUNTER = new AtomicInteger(0);
    private static final AtomicInteger CUSTOM_COUNTER = new AtomicInteger(0);
    private static long lastSeqSuffix = -1;
    private static long lastCustomSuffix = -1;

    /**
     * Generates a unique, monotonically incremented Sequence Number per test.
     * Prefix is loaded from the active environment config (uat.properties / prod.properties).
     * Format: [env prefix] + 4-digit suffix (timestamp + monotonic counter).
     * UAT  example: 704847892
     * PROD example: approved PROD Sequence Number from prod.properties
     */
    public static synchronized String getNextSequenceNumber() {
        if (TestConfig.isProd()) {
            String prodSeq = TestConfig.sequenceNumber();
            System.out.println("[SequenceNumberGenerator][PROD] Using approved PROD Sequence Number: " + prodSeq);
            return prodSeq;
        }
        String prefix = TestConfig.sequenceNumberPrefix();
        long shardOffset = Integer.getInteger("shard.id", 0) * 1000L;
        long suffix = (System.currentTimeMillis() + shardOffset + SEQ_COUNTER.incrementAndGet()) % 10000;
        if (suffix == lastSeqSuffix) {
            suffix = (suffix + 1) % 10000;
        }
        lastSeqSuffix = suffix;
        String lastFourDigits = String.format("%04d", suffix);
        String sequenceNumber = prefix + lastFourDigits;
        System.out.println("[SequenceNumberGenerator][" + TestConfig.appEnvName() + "] Generated Sequence Number: " + sequenceNumber);
        return sequenceNumber;
    }

    /**
     * Generates a unique, monotonically incremented 10-digit Custom Card number per test on UAT.
     * Preserves the leading 6 digits of default.custom.card and increments the last 4 digits.
     */
    public static synchronized String getNextCustomCard() {
        String baseCard = TestConfig.customCard();
        if (TestConfig.isProd() || baseCard == null || baseCard.length() < 6) {
            System.out.println("[SequenceNumberGenerator][" + TestConfig.appEnvName() + "] Using configured Custom Card: " + baseCard);
            return baseCard;
        }
        String prefix = baseCard.substring(0, baseCard.length() - 4);
        long shardOffset = Integer.getInteger("shard.id", 0) * 1000L;
        long suffix = (System.currentTimeMillis() + shardOffset + CUSTOM_COUNTER.incrementAndGet()) % 10000;
        if (suffix == lastCustomSuffix) {
            suffix = (suffix + 1) % 10000;
        }
        lastCustomSuffix = suffix;
        String customCard = prefix + String.format("%04d", suffix);
        System.out.println("[SequenceNumberGenerator][" + TestConfig.appEnvName() + "] Generated Custom Card: " + customCard);
        return customCard;
    }
}
