CREATE TABLE IF NOT EXISTS default.report_payments (
    generation UUID, ordinal Int64, deal String, sequence Int64,
    date String, event LowCardinality(String), amount String, balance String, days Int32,
    currency LowCardinality(String), scenario LowCardinality(String), bucket LowCardinality(String), pv String
) ENGINE=MergeTree ORDER BY (generation, ordinal);
