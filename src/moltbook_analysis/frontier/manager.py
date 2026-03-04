"""
URL Frontier manager for crawl orchestration.

Coordinates URL discovery, prioritization, deduplication, and scheduling.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urlparse

from moltbook_analysis.frontier.bloom_filter import ScalableBloomFilter
from moltbook_analysis.frontier.queue import PriorityQueue, URLPriority
from moltbook_analysis.frontier.statistics import FrontierStatistics
from moltbook_analysis.utils.hashing import normalize_url
from moltbook_analysis.utils.logging import get_logger

logger = get_logger(__name__)


@dataclass
class CrawlContext:
    """Context passed through the crawl pipeline."""

    url: str
    depth: int = 0
    parent_url: Optional[str] = None
    discovered_at: datetime = None
    retry_count: int = 0
    priority: int = 0
    content_type: Optional[str] = None
    domain: Optional[str] = None

    def __post_init__(self):
        if self.discovered_at is None:
            self.discovered_at = datetime.now(timezone.utc)


class FrontierManager:
    """
    Manages the URL frontier with priority scheduling and deduplication.

    Architecture:
    - Priority queue for URL scheduling
    - Scalable Bloom filter for URL deduplication
    - Per-domain queuing for politeness
    - Statistics tracking for monitoring
    """

    def __init__(
        self,
        redis_client: Optional["redis.asyncio.Redis"] = None,
        max_depth: int = 10,
        max_queue_size: int = 1_000_000,
        bloom_capacity: int = 10_000_000,
        bloom_error_rate: float = 0.001,
        allowed_domains: Optional[list[str]] = None,
    ) -> None:
        """
        Initialize the frontier manager.

        Args:
            redis_client: Optional Redis client for distributed operation
            max_depth: Maximum crawl depth
            max_queue_size: Maximum URLs in queue
            bloom_capacity: Expected number of unique URLs
            bloom_error_rate: False positive rate for Bloom filter
            allowed_domains: Domains allowed for crawling
        """
        self.redis = redis_client
        self.max_depth = max_depth
        self.allowed_domains = set(allowed_domains or ["moltbook.com", "www.moltbook.com"])

        # Initialize components
        self.queue = PriorityQueue(redis_client, max_size=max_queue_size)
        self.bloom = ScalableBloomFilter(
            redis_client,
            initial_capacity=bloom_capacity,
            error_rate=bloom_error_rate,
        )
        self.stats = FrontierStatistics(_redis=redis_client)

        logger.info(
            "Frontier manager initialized",
            max_depth=max_depth,
            max_queue_size=max_queue_size,
            allowed_domains=list(self.allowed_domains),
        )

    async def initialize(self, seed_urls: list[str]) -> int:
        """
        Initialize the frontier with seed URLs.

        Args:
            seed_urls: Initial URLs to crawl

        Returns:
            Number of URLs added
        """
        logger.info("Initializing frontier", seed_count=len(seed_urls))
        added = 0

        for url in seed_urls:
            success = await self.add_url(
                url=url,
                priority=URLPriority.CRITICAL,
                depth=0,
                parent_url=None,
            )
            if success:
                added += 1

        logger.info("Frontier initialized", urls_added=added)
        return added

    async def add_url(
        self,
        url: str,
        priority: URLPriority | int = URLPriority.NORMAL,
        depth: int = 0,
        parent_url: Optional[str] = None,
        content_type: Optional[str] = None,
    ) -> bool:
        """
        Add a URL to the frontier.

        Args:
            url: URL to add
            priority: Crawl priority
            depth: Crawl depth from seed
            parent_url: URL that linked to this one
            content_type: Expected content type (community, post, comment, user)

        Returns:
            True if URL was added, False if filtered or duplicate
        """
        # Normalize URL
        try:
            url = normalize_url(url)
        except Exception:
            return False

        # Extract domain
        try:
            domain = urlparse(url).netloc.lower()
        except Exception:
            return False

        # Domain filter
        if domain not in self.allowed_domains:
            await self.stats.increment("domain_filtered")
            return False

        # Depth filter
        if depth > self.max_depth:
            await self.stats.increment("depth_filtered")
            return False

        # Deduplication check
        if await self.bloom.contains(url):
            await self.stats.increment("duplicates_filtered")
            return False

        # Add to Bloom filter
        await self.bloom.add(url)

        # Add to queue
        success = await self.queue.push(
            url=url,
            priority=priority,
            depth=depth,
            parent_url=parent_url,
            content_type=content_type,
            domain=domain,
        )

        if success:
            await self.stats.increment("urls_discovered")
            await self.stats.increment_domain(domain)

        return success

    async def add_urls(
        self,
        urls: list[str],
        priority: URLPriority | int = URLPriority.NORMAL,
        depth: int = 0,
        parent_url: Optional[str] = None,
    ) -> int:
        """
        Add multiple URLs efficiently.

        Args:
            urls: URLs to add
            priority: Crawl priority
            depth: Crawl depth
            parent_url: Parent URL

        Returns:
            Number of URLs added
        """
        added = 0
        for url in urls:
            if await self.add_url(url, priority, depth, parent_url):
                added += 1
        return added

    async def get_next(self) -> Optional[CrawlContext]:
        """
        Get the next URL to crawl.

        Returns:
            CrawlContext with URL and metadata, or None if empty
        """
        result = await self.queue.pop()

        if result is None:
            return None

        url, metadata = result

        return CrawlContext(
            url=url,
            depth=metadata.get("depth", 0),
            parent_url=metadata.get("parent"),
            content_type=metadata.get("type"),
            domain=metadata.get("domain"),
            priority=metadata.get("priority", URLPriority.NORMAL),
        )

    async def get_batch(self, size: int = 10) -> list[CrawlContext]:
        """
        Get a batch of URLs to crawl.

        Args:
            size: Number of URLs to get

        Returns:
            List of CrawlContexts
        """
        batch = []
        for _ in range(size):
            ctx = await self.get_next()
            if ctx is None:
                break
            batch.append(ctx)
        return batch

    async def mark_complete(self, url: str, success: bool = True) -> None:
        """
        Mark a URL as crawled.

        Args:
            url: URL that was crawled
            success: Whether crawl succeeded
        """
        if success:
            await self.stats.increment("urls_crawled")
        else:
            await self.stats.increment("urls_failed")

        self.stats.last_url_time = datetime.now(timezone.utc)

    async def is_empty(self) -> bool:
        """Check if frontier is empty."""
        return await self.queue.is_empty()

    async def size(self) -> int:
        """Get number of URLs in queue."""
        return await self.queue.size()

    async def get_state(self) -> dict:
        """Get frontier state for checkpointing."""
        queue_stats = await self.queue.get_stats()
        bloom_stats = await self.bloom.get_stats()
        crawl_stats = await self.stats.get_all()

        return {
            "queue": queue_stats,
            "bloom_filter": bloom_stats,
            "statistics": crawl_stats,
            "max_depth": self.max_depth,
            "allowed_domains": list(self.allowed_domains),
        }

    async def restore_state(self, state: dict) -> None:
        """Restore frontier from checkpoint."""
        logger.info("Restoring frontier state")

        # Restore statistics
        if "statistics" in state:
            await self.stats.restore_checkpoint(state["statistics"])

        # Restore Bloom filter state
        if "bloom_filter" in state:
            await self.bloom.restore_state(state["bloom_filter"])

        logger.info(
            "Frontier state restored",
            queue_size=await self.queue.size(),
            urls_discovered=self.stats.urls_discovered,
        )

    async def clear(self) -> None:
        """Clear the frontier."""
        await self.queue.clear()
        await self.bloom.clear()
        await self.stats.reset()
        logger.info("Frontier cleared")

    def infer_content_type(self, url: str) -> Optional[str]:
        """
        Infer content type from URL pattern.

        Args:
            url: URL to analyze

        Returns:
            Inferred content type or None
        """
        path = urlparse(url).path.lower()

        # Moltbook URL patterns (similar to Reddit)
        if "/m/" in path:
            if "/comments/" in path:
                return "post"
            return "community"
        elif "/u/" in path or "/user/" in path:
            return "user"
        elif "/comment/" in path:
            return "comment"

        return None

    def get_priority_for_type(self, content_type: Optional[str]) -> URLPriority:
        """
        Get appropriate priority for content type.

        Args:
            content_type: Content type

        Returns:
            Priority level
        """
        priorities = {
            "community": URLPriority.HIGH,
            "post": URLPriority.NORMAL,
            "comment": URLPriority.NORMAL,
            "user": URLPriority.LOW,
        }
        return priorities.get(content_type, URLPriority.NORMAL)
