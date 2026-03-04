"""
Configuration management using Pydantic Settings.

Supports:
- YAML config files
- Environment variables
- CLI overrides
- Profile-based configs (dev/prod)
"""

from pathlib import Path
from typing import Optional

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class RedisSettings(BaseSettings):
    """Redis connection settings."""

    model_config = SettingsConfigDict(env_prefix="MOLTBOOK_ANALYSIS_REDIS_")

    host: str = "localhost"
    port: int = 6379
    db: int = 0
    password: Optional[str] = None
    socket_timeout: float = 5.0
    socket_connect_timeout: float = 5.0

    @property
    def url(self) -> str:
        """Get Redis URL for connection."""
        if self.password:
            return f"redis://:{self.password}@{self.host}:{self.port}/{self.db}"
        return f"redis://{self.host}:{self.port}/{self.db}"


class CrawlerSettings(BaseSettings):
    """Crawler engine settings."""

    model_config = SettingsConfigDict(env_prefix="MOLTBOOK_ANALYSIS_CRAWLER_")

    # Concurrency
    max_concurrency: int = Field(
        default=50, ge=1, le=500, description="Maximum concurrent requests"
    )
    max_per_host: int = Field(
        default=2, ge=1, le=50, description="Maximum concurrent requests per host"
    )

    # Timeouts (in seconds)
    request_timeout: float = Field(
        default=30.0, ge=1.0, description="Total request timeout"
    )
    connect_timeout: float = Field(
        default=10.0, ge=1.0, description="Connection timeout"
    )

    # Rate limiting
    requests_per_second: float = Field(
        default=1.0, ge=0.1, description="Global rate limit (conservative default)"
    )
    default_crawl_delay: float = Field(
        default=2.0, ge=0.1, description="Default delay between requests to same host"
    )

    # Identity
    user_agent: str = Field(
        default="Moltbook-analysis Research Crawler/0.1.0 (+https://github.com/moltbook-analysis; research@moltbook-analysis.org)",
        description="User-Agent header",
    )

    # Behavior
    max_depth: int = Field(default=10, ge=1, description="Maximum crawl depth")
    respect_robots_txt: bool = Field(default=True, description="Honor robots.txt")
    max_retries: int = Field(default=3, ge=0, description="Max retry attempts")
    retry_backoff_factor: float = Field(
        default=2.0, ge=1.0, description="Exponential backoff factor"
    )

    # Checkpointing
    checkpoint_interval_seconds: int = Field(
        default=300, ge=60, description="Checkpoint frequency in seconds"
    )
    checkpoint_interval_urls: int = Field(
        default=1000, ge=100, description="Checkpoint every N URLs"
    )

    # Limits
    max_urls: Optional[int] = Field(
        default=None, description="Maximum URLs to crawl (None for unlimited)"
    )
    max_pages_per_domain: Optional[int] = Field(
        default=None, description="Maximum pages per domain"
    )

    # Content
    max_content_length: int = Field(
        default=10 * 1024 * 1024, description="Maximum content size (10MB)"
    )
    allowed_content_types: list[str] = Field(
        default=["text/html", "application/xhtml+xml"],
        description="Allowed content types",
    )


class StorageSettings(BaseSettings):
    """Storage settings for Parquet and JSONL files."""

    model_config = SettingsConfigDict(env_prefix="MOLTBOOK_ANALYSIS_STORAGE_")

    base_path: Path = Field(default=Path("./data"), description="Base storage path")

    # Parquet settings
    parquet_batch_size: int = Field(
        default=100, ge=10, description="Rows per Parquet batch"
    )
    parquet_row_group_size: int = Field(
        default=10000, ge=100, description="Rows per row group"
    )
    parquet_compression: str = Field(
        default="zstd", description="Parquet compression algorithm"
    )
    parquet_compression_level: int = Field(
        default=3, ge=1, le=22, description="Compression level"
    )

    # JSONL settings
    jsonl_batch_size: int = Field(
        default=50, ge=10, description="Records per JSONL batch"
    )
    jsonl_compression: str = Field(
        default="zstd", description="JSONL compression algorithm"
    )

    # File rotation
    max_file_size_mb: int = Field(
        default=128, ge=1, description="Max file size before rotation (MB)"
    )
    max_records_per_file: int = Field(
        default=1000000, description="Max records per file"
    )

    @property
    def raw_path(self) -> Path:
        """Path for raw responses."""
        return self.base_path / "raw"

    @property
    def parquet_path(self) -> Path:
        """Path for Parquet files."""
        return self.base_path / "parquet"

    @property
    def metadata_path(self) -> Path:
        """Path for JSONL metadata."""
        return self.base_path / "metadata"

    @property
    def checkpoint_path(self) -> Path:
        """Path for checkpoints."""
        return self.base_path / "checkpoints"


class AnonymizationSettings(BaseSettings):
    """Anonymization settings for PII removal."""

    model_config = SettingsConfigDict(env_prefix="MOLTBOOK_ANALYSIS_ANON_")

    enabled: bool = Field(default=True, description="Enable anonymization by default")
    hash_salt: str = Field(
        default="CHANGE_THIS_IN_PRODUCTION",
        description="Salt for consistent hashing (MUST change in production)",
    )

    # PII types to redact
    redact_emails: bool = Field(default=True, description="Redact email addresses")
    redact_names: bool = Field(default=True, description="Redact person names")
    redact_api_keys: bool = Field(default=True, description="Redact API keys/tokens")
    redact_urls: bool = Field(default=False, description="Redact external URLs")
    redact_phone_numbers: bool = Field(default=True, description="Redact phone numbers")
    redact_ip_addresses: bool = Field(default=True, description="Redact IP addresses")

    # Behavior
    preserve_structure: bool = Field(
        default=True, description="Preserve text structure with placeholders"
    )
    placeholder_format: str = Field(
        default="<{entity_type}>", description="Format for redaction placeholders"
    )

    # Validation
    @field_validator("hash_salt")
    @classmethod
    def validate_salt(cls, v: str) -> str:
        if v == "CHANGE_THIS_IN_PRODUCTION":
            import warnings

            warnings.warn(
                "Using default hash salt! Change MOLTBOOK_ANALYSIS_ANON_HASH_SALT in production.",
                UserWarning,
                stacklevel=2,
            )
        return v


class FrontierSettings(BaseSettings):
    """URL frontier settings."""

    model_config = SettingsConfigDict(env_prefix="MOLTBOOK_ANALYSIS_FRONTIER_")

    # Bloom filter
    bloom_capacity: int = Field(
        default=10_000_000, description="Expected number of URLs"
    )
    bloom_error_rate: float = Field(
        default=0.001, description="False positive rate (0.1%)"
    )

    # Priority queue
    max_queue_size: int = Field(
        default=1_000_000, description="Maximum queue size"
    )
    priority_levels: int = Field(default=5, description="Number of priority levels")

    # Domain filtering
    allowed_domains: list[str] = Field(
        default=["moltbook.com", "www.moltbook.com"],
        description="Allowed domains to crawl",
    )


class Settings(BaseSettings):
    """Root settings aggregating all subsettings."""

    model_config = SettingsConfigDict(
        env_prefix="MOLTBOOK_ANALYSIS_",
        env_file=".env",
        env_nested_delimiter="__",
        extra="ignore",
    )

    # Environment
    environment: str = Field(default="development", description="Environment name")
    debug: bool = Field(default=False, description="Debug mode")
    log_level: str = Field(default="INFO", description="Logging level")

    # Subsettings
    redis: RedisSettings = Field(default_factory=RedisSettings)
    crawler: CrawlerSettings = Field(default_factory=CrawlerSettings)
    storage: StorageSettings = Field(default_factory=StorageSettings)
    anonymization: AnonymizationSettings = Field(default_factory=AnonymizationSettings)
    frontier: FrontierSettings = Field(default_factory=FrontierSettings)

    # Seed URLs
    seed_urls: list[str] = Field(
        default=[
            "https://moltbook.com/",
            "https://moltbook.com/m",
        ],
        description="Initial seed URLs for crawling",
    )

    @classmethod
    def from_yaml(cls, path: Path) -> "Settings":
        """Load settings from YAML file with environment override."""
        import yaml

        with open(path) as f:
            data = yaml.safe_load(f) or {}

        return cls(**data)

    def ensure_directories(self) -> None:
        """Create necessary directories if they don't exist."""
        dirs = [
            self.storage.base_path,
            self.storage.raw_path,
            self.storage.parquet_path,
            self.storage.metadata_path,
            self.storage.checkpoint_path,
        ]
        for d in dirs:
            d.mkdir(parents=True, exist_ok=True)
