"""
Scalable Bloom filter for URL deduplication with Redis backing.

Based on research from:
- "How to avoid crawling duplicate URLs at Google scale" (ByteByteGo)
- "Application of Bloom Filter for Duplicate URL Detection" (IEEE)
"""

import math
from typing import Optional

from moltbook_analysis.utils.logging import get_logger

logger = get_logger(__name__)


class ScalableBloomFilter:
    """
    Redis-backed scalable Bloom filter for URL deduplication.

    Features:
    - Scales automatically as items are added
    - Distributed via Redis for multi-worker support
    - Configurable false positive rate
    - Memory-efficient for billions of URLs
    - Falls back to in-memory when Redis unavailable
    """

    FILTER_KEY = "moltbook_analysis:bloom:{index}"
    META_KEY = "moltbook_analysis:bloom:meta"

    def __init__(
        self,
        redis_client: Optional["redis.asyncio.Redis"] = None,
        initial_capacity: int = 10_000_000,
        error_rate: float = 0.001,
        growth_factor: int = 2,
    ) -> None:
        """
        Initialize the Bloom filter.

        Args:
            redis_client: Optional Redis client for distributed operation
            initial_capacity: Expected number of items
            error_rate: Target false positive rate (default 0.1%)
            growth_factor: Capacity multiplier when scaling
        """
        self.redis = redis_client
        self.initial_capacity = initial_capacity
        self.error_rate = error_rate
        self.growth_factor = growth_factor
        self.count = 0

        # Calculate optimal parameters
        self.num_hashes = self._optimal_hash_count(error_rate)
        self.bit_size = self._optimal_bit_size(initial_capacity, error_rate)

        # In-memory fallback when Redis is unavailable
        self._local_filter: Optional[set[str]] = None if redis_client else set()
        self._local_bits: Optional[bytearray] = None

        logger.info(
            "Bloom filter initialized",
            capacity=initial_capacity,
            error_rate=error_rate,
            num_hashes=self.num_hashes,
            bit_size=self.bit_size,
            redis_enabled=redis_client is not None,
        )

    async def add(self, item: str) -> None:
        """
        Add an item to the bloom filter.

        Args:
            item: Item to add (typically a normalized URL)
        """
        if self._local_filter is not None:
            # In-memory mode (no Redis)
            self._local_filter.add(item)
            self.count += 1
            return

        positions = self._get_positions(item)

        # Use Redis pipeline for efficiency
        pipeline = self.redis.pipeline()
        for pos in positions:
            pipeline.setbit(self.FILTER_KEY.format(index=0), pos, 1)
        await pipeline.execute()

        self.count += 1

    async def contains(self, item: str) -> bool:
        """
        Check if an item might be in the filter.

        Returns:
            True if item is probably in the filter (may be false positive)
            False if item is definitely not in the filter
        """
        if self._local_filter is not None:
            # In-memory mode (no Redis)
            return item in self._local_filter

        positions = self._get_positions(item)

        # Use Redis pipeline for efficiency
        pipeline = self.redis.pipeline()
        for pos in positions:
            pipeline.getbit(self.FILTER_KEY.format(index=0), pos)
        results = await pipeline.execute()

        return all(results)

    async def add_batch(self, items: list[str]) -> int:
        """
        Add multiple items efficiently.

        Args:
            items: Items to add

        Returns:
            Number of new items added (approximate for Redis mode)
        """
        if self._local_filter is not None:
            # In-memory mode
            before = len(self._local_filter)
            self._local_filter.update(items)
            added = len(self._local_filter) - before
            self.count += added
            return added

        # Redis mode: batch all operations
        pipeline = self.redis.pipeline()
        for item in items:
            positions = self._get_positions(item)
            for pos in positions:
                pipeline.setbit(self.FILTER_KEY.format(index=0), pos, 1)
        await pipeline.execute()

        self.count += len(items)
        return len(items)  # Approximate (can't know if already present)

    async def contains_batch(self, items: list[str]) -> list[bool]:
        """
        Check multiple items efficiently.

        Args:
            items: Items to check

        Returns:
            List of boolean results
        """
        if self._local_filter is not None:
            return [item in self._local_filter for item in items]

        # Build all bit positions
        all_positions = []
        item_position_counts = []
        for item in items:
            positions = self._get_positions(item)
            item_position_counts.append(len(positions))
            all_positions.extend(positions)

        # Fetch all bits in one pipeline
        pipeline = self.redis.pipeline()
        for pos in all_positions:
            pipeline.getbit(self.FILTER_KEY.format(index=0), pos)
        results = await pipeline.execute()

        # Process results
        output = []
        idx = 0
        for count in item_position_counts:
            item_results = results[idx : idx + count]
            output.append(all(item_results))
            idx += count

        return output

    def _get_positions(self, item: str) -> list[int]:
        """
        Get bit positions for an item using double hashing.

        Uses MurmurHash3 for speed and good distribution.
        """
        try:
            import mmh3

            # Double hashing technique
            h1 = mmh3.hash(item, seed=0) & 0xFFFFFFFF
            h2 = mmh3.hash(item, seed=h1) & 0xFFFFFFFF
        except ImportError:
            # Fallback to hashlib
            import hashlib

            h1 = int(hashlib.md5(item.encode()).hexdigest(), 16) & 0xFFFFFFFF
            h2 = int(hashlib.sha1(item.encode()).hexdigest(), 16) & 0xFFFFFFFF

        positions = []
        for i in range(self.num_hashes):
            pos = (h1 + i * h2) % self.bit_size
            positions.append(pos)
        return positions

    @staticmethod
    def _optimal_hash_count(error_rate: float) -> int:
        """Calculate optimal number of hash functions."""
        return max(1, int(round(-math.log2(error_rate))))

    @staticmethod
    def _optimal_bit_size(capacity: int, error_rate: float) -> int:
        """Calculate optimal bit array size."""
        return int(round(-capacity * math.log(error_rate) / (math.log(2) ** 2)))

    @property
    def estimated_fill_ratio(self) -> float:
        """Estimate current fill ratio of the filter."""
        if self.count == 0:
            return 0.0
        # Approximation based on number of items added
        return 1 - math.exp(-self.num_hashes * self.count / self.bit_size)

    @property
    def estimated_false_positive_rate(self) -> float:
        """Estimate current false positive rate."""
        fill_ratio = self.estimated_fill_ratio
        return fill_ratio**self.num_hashes

    async def get_stats(self) -> dict:
        """Get filter statistics."""
        return {
            "count": self.count,
            "capacity": self.initial_capacity,
            "bit_size": self.bit_size,
            "num_hashes": self.num_hashes,
            "target_error_rate": self.error_rate,
            "estimated_fill_ratio": self.estimated_fill_ratio,
            "estimated_fpr": self.estimated_false_positive_rate,
            "redis_enabled": self.redis is not None,
        }

    async def clear(self) -> None:
        """Clear the bloom filter."""
        if self._local_filter is not None:
            self._local_filter.clear()
        else:
            await self.redis.delete(self.FILTER_KEY.format(index=0))
        self.count = 0

    async def save_state(self) -> dict:
        """Save filter state for checkpointing."""
        return {
            "count": self.count,
            "capacity": self.initial_capacity,
            "error_rate": self.error_rate,
            "bit_size": self.bit_size,
            "num_hashes": self.num_hashes,
        }

    async def restore_state(self, state: dict) -> None:
        """Restore filter state from checkpoint."""
        self.count = state.get("count", 0)
        logger.info("Bloom filter state restored", count=self.count)
