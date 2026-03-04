"""
Global statistics tracking for crawl monitoring.

Provides real-time and aggregate statistics for the crawler.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

from moltbook_analysis.utils.logging import get_logger

logger = get_logger(__name__)


@dataclass
class FrontierStatistics:
    """
    Real-time statistics for the URL frontier and crawler.

    Can be backed by Redis for distributed tracking.
    """

    # Counters
    urls_discovered: int = 0
    urls_crawled: int = 0
    urls_failed: int = 0
    urls_skipped: int = 0
    duplicates_filtered: int = 0
    depth_filtered: int = 0
    domain_filtered: int = 0
    robots_filtered: int = 0

    # Content stats
    bytes_downloaded: int = 0
    pages_parsed: int = 0
    content_items_extracted: int = 0
    actors_discovered: int = 0
    communities_discovered: int = 0

    # Time tracking
    start_time: Optional[datetime] = None
    last_checkpoint: Optional[datetime] = None
    last_url_time: Optional[datetime] = None

    # Domain stats
    domains_seen: dict[str, int] = field(default_factory=dict)

    # Error tracking
    error_counts: dict[str, int] = field(default_factory=dict)

    # Redis client for distributed mode
    _redis: Optional["redis.asyncio.Redis"] = field(default=None, repr=False)
    _redis_prefix: str = "moltbook_analysis:stats"

    def __post_init__(self) -> None:
        if self.start_time is None:
            self.start_time = datetime.now(timezone.utc)

    @property
    def crawl_rate(self) -> float:
        """Calculate pages per second."""
        if not self.start_time:
            return 0.0
        elapsed = (datetime.now(timezone.utc) - self.start_time).total_seconds()
        return self.urls_crawled / elapsed if elapsed > 0 else 0.0

    @property
    def success_rate(self) -> float:
        """Calculate success rate."""
        total = self.urls_crawled + self.urls_failed
        return self.urls_crawled / total if total > 0 else 0.0

    @property
    def duplicate_rate(self) -> float:
        """Calculate duplicate detection rate."""
        total = self.urls_discovered + self.duplicates_filtered
        return self.duplicates_filtered / total if total > 0 else 0.0

    @property
    def elapsed_seconds(self) -> float:
        """Get elapsed time in seconds."""
        if not self.start_time:
            return 0.0
        return (datetime.now(timezone.utc) - self.start_time).total_seconds()

    async def increment(self, stat: str, value: int = 1) -> None:
        """
        Increment a statistic.

        Args:
            stat: Statistic name
            value: Amount to increment
        """
        if hasattr(self, stat):
            current = getattr(self, stat)
            setattr(self, stat, current + value)

        if self._redis:
            await self._redis.hincrby(f"{self._redis_prefix}:counters", stat, value)

    async def increment_domain(self, domain: str) -> None:
        """Track domain visit."""
        self.domains_seen[domain] = self.domains_seen.get(domain, 0) + 1

        if self._redis:
            await self._redis.hincrby(f"{self._redis_prefix}:domains", domain, 1)

    async def record_error(self, error_type: str) -> None:
        """Record an error occurrence."""
        self.error_counts[error_type] = self.error_counts.get(error_type, 0) + 1
        self.urls_failed += 1

        if self._redis:
            await self._redis.hincrby(f"{self._redis_prefix}:errors", error_type, 1)
            await self._redis.hincrby(f"{self._redis_prefix}:counters", "urls_failed", 1)

    async def get_all(self) -> dict:
        """Get all statistics as a dictionary."""
        if self._redis:
            # Fetch from Redis
            counters = await self._redis.hgetall(f"{self._redis_prefix}:counters")
            domains = await self._redis.hgetall(f"{self._redis_prefix}:domains")
            errors = await self._redis.hgetall(f"{self._redis_prefix}:errors")

            return {
                "counters": {
                    k.decode(): int(v) for k, v in counters.items()
                },
                "domains": {
                    k.decode(): int(v) for k, v in domains.items()
                },
                "errors": {
                    k.decode(): int(v) for k, v in errors.items()
                },
                "computed": {
                    "crawl_rate": self.crawl_rate,
                    "success_rate": self.success_rate,
                    "duplicate_rate": self.duplicate_rate,
                    "elapsed_seconds": self.elapsed_seconds,
                },
            }

        return {
            "counters": {
                "urls_discovered": self.urls_discovered,
                "urls_crawled": self.urls_crawled,
                "urls_failed": self.urls_failed,
                "urls_skipped": self.urls_skipped,
                "duplicates_filtered": self.duplicates_filtered,
                "depth_filtered": self.depth_filtered,
                "domain_filtered": self.domain_filtered,
                "robots_filtered": self.robots_filtered,
                "bytes_downloaded": self.bytes_downloaded,
                "pages_parsed": self.pages_parsed,
                "content_items_extracted": self.content_items_extracted,
                "actors_discovered": self.actors_discovered,
                "communities_discovered": self.communities_discovered,
            },
            "domains": dict(self.domains_seen),
            "errors": dict(self.error_counts),
            "computed": {
                "crawl_rate": self.crawl_rate,
                "success_rate": self.success_rate,
                "duplicate_rate": self.duplicate_rate,
                "elapsed_seconds": self.elapsed_seconds,
            },
            "timing": {
                "start_time": self.start_time.isoformat() if self.start_time else None,
                "last_checkpoint": (
                    self.last_checkpoint.isoformat() if self.last_checkpoint else None
                ),
                "last_url_time": (
                    self.last_url_time.isoformat() if self.last_url_time else None
                ),
            },
        }

    async def save_checkpoint(self) -> dict:
        """Save current state for checkpointing."""
        self.last_checkpoint = datetime.now(timezone.utc)
        return await self.get_all()

    async def restore_checkpoint(self, data: dict) -> None:
        """Restore state from checkpoint."""
        counters = data.get("counters", {})
        for key, value in counters.items():
            if hasattr(self, key):
                setattr(self, key, value)

        self.domains_seen = data.get("domains", {})
        self.error_counts = data.get("errors", {})

        timing = data.get("timing", {})
        if timing.get("start_time"):
            self.start_time = datetime.fromisoformat(timing["start_time"])

        logger.info(
            "Statistics restored from checkpoint",
            urls_crawled=self.urls_crawled,
            urls_discovered=self.urls_discovered,
        )

    async def reset(self) -> None:
        """Reset all statistics."""
        self.urls_discovered = 0
        self.urls_crawled = 0
        self.urls_failed = 0
        self.urls_skipped = 0
        self.duplicates_filtered = 0
        self.depth_filtered = 0
        self.domain_filtered = 0
        self.robots_filtered = 0
        self.bytes_downloaded = 0
        self.pages_parsed = 0
        self.content_items_extracted = 0
        self.actors_discovered = 0
        self.communities_discovered = 0
        self.domains_seen = {}
        self.error_counts = {}
        self.start_time = datetime.now(timezone.utc)
        self.last_checkpoint = None
        self.last_url_time = None

        if self._redis:
            await self._redis.delete(
                f"{self._redis_prefix}:counters",
                f"{self._redis_prefix}:domains",
                f"{self._redis_prefix}:errors",
            )

    def format_summary(self) -> str:
        """Format a human-readable summary."""
        lines = [
            "=== Crawl Statistics ===",
            f"URLs Discovered: {self.urls_discovered:,}",
            f"URLs Crawled: {self.urls_crawled:,}",
            f"URLs Failed: {self.urls_failed:,}",
            f"Duplicates Filtered: {self.duplicates_filtered:,}",
            f"",
            f"Crawl Rate: {self.crawl_rate:.2f} pages/sec",
            f"Success Rate: {self.success_rate * 100:.1f}%",
            f"Duplicate Rate: {self.duplicate_rate * 100:.1f}%",
            f"",
            f"Content Items: {self.content_items_extracted:,}",
            f"Actors: {self.actors_discovered:,}",
            f"Communities: {self.communities_discovered:,}",
            f"",
            f"Elapsed: {self.elapsed_seconds / 60:.1f} minutes",
            f"Domains: {len(self.domains_seen)}",
        ]

        if self.error_counts:
            lines.append("")
            lines.append("Errors:")
            for error, count in sorted(
                self.error_counts.items(), key=lambda x: x[1], reverse=True
            )[:5]:
                lines.append(f"  {error}: {count}")

        return "\n".join(lines)
