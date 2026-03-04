"""
Prometheus metrics for crawler monitoring.

Provides counters, gauges, and histograms for observability.
"""

try:
    from prometheus_client import Counter, Gauge, Histogram, Info

    # Crawler info
    CRAWLER_INFO = Info("moltbook_analysis_crawler", "Crawler information")

    # URL metrics
    URLS_DISCOVERED = Counter(
        "moltbook_analysis_urls_discovered_total",
        "Total URLs discovered",
        ["content_type"],
    )

    URLS_CRAWLED = Counter(
        "moltbook_analysis_urls_crawled_total",
        "Total URLs crawled",
        ["status"],
    )

    URLS_FAILED = Counter(
        "moltbook_analysis_urls_failed_total",
        "Total URLs failed",
        ["error_type"],
    )

    # Performance metrics
    CRAWL_DURATION = Histogram(
        "moltbook_analysis_crawl_duration_seconds",
        "Time to crawl a single URL",
        buckets=[0.1, 0.5, 1.0, 2.0, 5.0, 10.0, 30.0],
    )

    FRONTIER_SIZE = Gauge(
        "moltbook_analysis_frontier_size",
        "Current size of URL frontier",
    )

    ACTIVE_WORKERS = Gauge(
        "moltbook_analysis_active_workers",
        "Number of active crawler workers",
    )

    # Storage metrics
    PARQUET_WRITES = Counter(
        "moltbook_analysis_parquet_writes_total",
        "Total Parquet write operations",
        ["table"],
    )

    STORAGE_BYTES = Counter(
        "moltbook_analysis_storage_bytes_total",
        "Total bytes written to storage",
        ["format"],
    )

    # Deduplication metrics
    DUPLICATES_DETECTED = Counter(
        "moltbook_analysis_duplicates_detected_total",
        "Total duplicates detected",
        ["type"],  # url, content
    )

    BLOOM_FILTER_SIZE = Gauge(
        "moltbook_analysis_bloom_filter_size",
        "Bloom filter size (items)",
    )

    # Anonymization metrics
    PII_ENTITIES_DETECTED = Counter(
        "moltbook_analysis_pii_entities_detected_total",
        "Total PII entities detected",
        ["entity_type"],
    )

    ANONYMIZATION_DURATION = Histogram(
        "moltbook_analysis_anonymization_duration_seconds",
        "Time to anonymize content",
        buckets=[0.01, 0.05, 0.1, 0.5, 1.0],
    )

except ImportError:
    # Fallback when prometheus_client not installed
    class DummyMetric:
        def __init__(self, *args, **kwargs):
            pass

        def labels(self, *args, **kwargs):
            return self

        def inc(self, *args, **kwargs):
            pass

        def dec(self, *args, **kwargs):
            pass

        def set(self, *args, **kwargs):
            pass

        def observe(self, *args, **kwargs):
            pass

        def info(self, *args, **kwargs):
            pass

    CRAWLER_INFO = DummyMetric()
    URLS_DISCOVERED = DummyMetric()
    URLS_CRAWLED = DummyMetric()
    URLS_FAILED = DummyMetric()
    CRAWL_DURATION = DummyMetric()
    FRONTIER_SIZE = DummyMetric()
    ACTIVE_WORKERS = DummyMetric()
    PARQUET_WRITES = DummyMetric()
    STORAGE_BYTES = DummyMetric()
    DUPLICATES_DETECTED = DummyMetric()
    BLOOM_FILTER_SIZE = DummyMetric()
    PII_ENTITIES_DETECTED = DummyMetric()
    ANONYMIZATION_DURATION = DummyMetric()
