"""
Priority queue implementation for URL frontier.

Redis-backed for distributed crawling, with in-memory fallback.
"""

import heapq
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import IntEnum
from typing import Optional

from moltbook_analysis.utils.logging import get_logger

logger = get_logger(__name__)


class URLPriority(IntEnum):
    """URL priority levels for crawl scheduling."""

    CRITICAL = 0  # Seed URLs, high-value pages
    HIGH = 10  # Community pages, popular content
    NORMAL = 50  # Regular posts, comments
    LOW = 100  # User profiles, old content
    BACKGROUND = 200  # Discovery, exploration


@dataclass(order=True)
class URLEntry:
    """Entry in the URL priority queue."""

    priority: float = field(compare=True)
    url: str = field(compare=False)
    depth: int = field(default=0, compare=False)
    parent_url: Optional[str] = field(default=None, compare=False)
    discovered_at: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc), compare=False
    )
    content_type: Optional[str] = field(default=None, compare=False)
    domain: Optional[str] = field(default=None, compare=False)


class PriorityQueue:
    """
    Priority queue for URL scheduling.

    Uses Redis sorted sets for distributed operation,
    falls back to heapq for local mode.
    """

    QUEUE_KEY = "moltbook_analysis:frontier:queue"
    METADATA_KEY = "moltbook_analysis:frontier:metadata"

    def __init__(
        self,
        redis_client: Optional["redis.asyncio.Redis"] = None,
        max_size: int = 1_000_000,
    ) -> None:
        """
        Initialize the priority queue.

        Args:
            redis_client: Optional Redis client
            max_size: Maximum queue size
        """
        self.redis = redis_client
        self.max_size = max_size

        # In-memory fallback
        self._local_queue: Optional[list[URLEntry]] = None if redis_client else []
        self._local_metadata: Optional[dict[str, dict]] = None if redis_client else {}

        if self._local_queue is not None:
            heapq.heapify(self._local_queue)

        logger.info(
            "Priority queue initialized",
            max_size=max_size,
            redis_enabled=redis_client is not None,
        )

    async def push(
        self,
        url: str,
        priority: URLPriority | int,
        depth: int = 0,
        parent_url: Optional[str] = None,
        content_type: Optional[str] = None,
        domain: Optional[str] = None,
    ) -> bool:
        """
        Add URL to the queue.

        Args:
            url: URL to add
            priority: Priority level
            depth: Crawl depth
            parent_url: Parent URL
            content_type: Expected content type
            domain: URL domain

        Returns:
            True if added, False if queue full
        """
        # Calculate score (lower = higher priority)
        score = self._calculate_score(priority, depth, content_type)

        if self._local_queue is not None:
            # Local mode
            if len(self._local_queue) >= self.max_size:
                return False

            entry = URLEntry(
                priority=score,
                url=url,
                depth=depth,
                parent_url=parent_url,
                content_type=content_type,
                domain=domain,
            )
            heapq.heappush(self._local_queue, entry)

            self._local_metadata[url] = {
                "depth": depth,
                "parent": parent_url,
                "type": content_type,
                "domain": domain,
            }
            return True

        # Redis mode
        queue_size = await self.redis.zcard(self.QUEUE_KEY)
        if queue_size >= self.max_size:
            return False

        # Add to sorted set
        await self.redis.zadd(self.QUEUE_KEY, {url: score})

        # Store metadata
        import json

        metadata = {
            "depth": depth,
            "parent": parent_url,
            "type": content_type,
            "domain": domain,
            "discovered_at": datetime.now(timezone.utc).isoformat(),
        }
        await self.redis.hset(self.METADATA_KEY, url, json.dumps(metadata))

        return True

    async def pop(self) -> Optional[tuple[str, dict]]:
        """
        Remove and return the highest priority URL.

        Returns:
            Tuple of (url, metadata) or None if empty
        """
        if self._local_queue is not None:
            # Local mode
            if not self._local_queue:
                return None

            entry = heapq.heappop(self._local_queue)
            metadata = self._local_metadata.pop(entry.url, {})

            return (entry.url, metadata)

        # Redis mode: pop from sorted set (lowest score = highest priority)
        result = await self.redis.zpopmin(self.QUEUE_KEY, count=1)

        if not result:
            return None

        url_bytes, _score = result[0]
        url = url_bytes.decode() if isinstance(url_bytes, bytes) else url_bytes

        # Get and remove metadata
        import json

        metadata_str = await self.redis.hget(self.METADATA_KEY, url)
        await self.redis.hdel(self.METADATA_KEY, url)

        metadata = {}
        if metadata_str:
            metadata_str = (
                metadata_str.decode()
                if isinstance(metadata_str, bytes)
                else metadata_str
            )
            metadata = json.loads(metadata_str)

        return (url, metadata)

    async def peek(self) -> Optional[tuple[str, float]]:
        """
        Peek at the highest priority URL without removing it.

        Returns:
            Tuple of (url, score) or None if empty
        """
        if self._local_queue is not None:
            if not self._local_queue:
                return None
            entry = self._local_queue[0]
            return (entry.url, entry.priority)

        # Redis mode
        result = await self.redis.zrange(
            self.QUEUE_KEY, 0, 0, withscores=True
        )

        if not result:
            return None

        url_bytes, score = result[0]
        url = url_bytes.decode() if isinstance(url_bytes, bytes) else url_bytes
        return (url, score)

    async def size(self) -> int:
        """Get current queue size."""
        if self._local_queue is not None:
            return len(self._local_queue)
        return await self.redis.zcard(self.QUEUE_KEY)

    async def is_empty(self) -> bool:
        """Check if queue is empty."""
        return await self.size() == 0

    async def clear(self) -> None:
        """Clear the queue."""
        if self._local_queue is not None:
            self._local_queue.clear()
            self._local_metadata.clear()
            return

        await self.redis.delete(self.QUEUE_KEY, self.METADATA_KEY)

    def _calculate_score(
        self,
        priority: URLPriority | int,
        depth: int,
        content_type: Optional[str],
    ) -> float:
        """
        Calculate queue score for URL.

        Lower score = higher priority.
        """
        base_score = float(priority)

        # Boost by content type
        type_boosts = {
            "community": -20,
            "post": -10,
            "comment": 0,
            "user": 10,
        }
        if content_type:
            base_score += type_boosts.get(content_type, 0)

        # Penalize by depth
        base_score += depth * 5

        return base_score

    async def get_stats(self) -> dict:
        """Get queue statistics."""
        size = await self.size()

        if self._local_queue is not None:
            # Calculate depth distribution from local queue
            depth_dist = {}
            type_dist = {}
            for entry in self._local_queue:
                depth_dist[entry.depth] = depth_dist.get(entry.depth, 0) + 1
                if entry.content_type:
                    type_dist[entry.content_type] = type_dist.get(entry.content_type, 0) + 1

            return {
                "size": size,
                "max_size": self.max_size,
                "utilization": size / self.max_size if self.max_size > 0 else 0,
                "depth_distribution": depth_dist,
                "type_distribution": type_dist,
                "redis_enabled": False,
            }

        return {
            "size": size,
            "max_size": self.max_size,
            "utilization": size / self.max_size if self.max_size > 0 else 0,
            "redis_enabled": True,
        }
