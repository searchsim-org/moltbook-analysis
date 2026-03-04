"""
SimHash-based content deduplication for near-duplicate detection.

Implements locality-sensitive hashing for detecting similar content
across posts and comments.

References:
- Charikar's SimHash algorithm
- Google's web duplicate detection
"""

import re
from collections import Counter
from dataclasses import dataclass
from typing import Optional

from moltbook_analysis.utils.logging import get_logger

logger = get_logger(__name__)


@dataclass
class SimHashResult:
    """Result of SimHash computation."""

    fingerprint: int
    is_duplicate: bool
    similar_to: Optional[str] = None  # ID of similar content
    hamming_distance: int = 0


class SimHashDeduplicator:
    """
    SimHash-based near-duplicate content detector.

    Features:
    - 64-bit fingerprints for efficient storage
    - Hamming distance threshold for similarity
    - Redis-backed index for fast lookup
    - Configurable similarity threshold
    """

    INDEX_KEY = "moltbook_analysis:simhash:index"
    FINGERPRINT_KEY = "moltbook_analysis:simhash:fp:{fp}"

    # Hamming distance threshold (3 bits = ~97% similar)
    DEFAULT_THRESHOLD = 3

    def __init__(
        self,
        redis_client: Optional["redis.asyncio.Redis"] = None,
        threshold: int = DEFAULT_THRESHOLD,
        hash_bits: int = 64,
    ) -> None:
        """
        Initialize the SimHash deduplicator.

        Args:
            redis_client: Optional Redis client for distributed operation
            threshold: Maximum Hamming distance for duplicates
            hash_bits: Number of bits in fingerprint (default 64)
        """
        self.redis = redis_client
        self.threshold = threshold
        self.hash_bits = hash_bits

        # In-memory index when Redis unavailable
        self._local_index: Optional[dict[int, str]] = None if redis_client else {}

        logger.info(
            "SimHash deduplicator initialized",
            threshold=threshold,
            hash_bits=hash_bits,
            redis_enabled=redis_client is not None,
        )

    def compute_simhash(self, text: str) -> int:
        """
        Compute SimHash fingerprint for text.

        Args:
            text: Text content to fingerprint

        Returns:
            64-bit SimHash fingerprint
        """
        # Preprocess text
        text = self._preprocess(text)

        # Generate shingles (word n-grams)
        shingles = self._generate_shingles(text, n=3)

        if not shingles:
            return 0

        # Initialize vector
        v = [0] * self.hash_bits

        # Hash each shingle and update vector
        for shingle, count in Counter(shingles).items():
            h = self._hash_shingle(shingle)
            for i in range(self.hash_bits):
                if h & (1 << i):
                    v[i] += count
                else:
                    v[i] -= count

        # Convert to fingerprint
        fingerprint = 0
        for i in range(self.hash_bits):
            if v[i] > 0:
                fingerprint |= 1 << i

        return fingerprint

    async def check_duplicate(
        self, text: str, content_id: str
    ) -> SimHashResult:
        """
        Check if content is a near-duplicate and optionally index it.

        Args:
            text: Text content to check
            content_id: Unique identifier for this content

        Returns:
            SimHashResult with duplicate information
        """
        fingerprint = self.compute_simhash(text)

        if fingerprint == 0:
            # Empty or very short content
            return SimHashResult(fingerprint=0, is_duplicate=False)

        # Check against existing fingerprints
        similar_id, distance = await self._find_similar(fingerprint)

        if similar_id and distance <= self.threshold:
            return SimHashResult(
                fingerprint=fingerprint,
                is_duplicate=True,
                similar_to=similar_id,
                hamming_distance=distance,
            )

        # Index the new fingerprint
        await self._add_fingerprint(fingerprint, content_id)

        return SimHashResult(fingerprint=fingerprint, is_duplicate=False)

    async def add_content(self, text: str, content_id: str) -> int:
        """
        Add content to the index without checking for duplicates.

        Args:
            text: Text content
            content_id: Unique identifier

        Returns:
            SimHash fingerprint
        """
        fingerprint = self.compute_simhash(text)
        if fingerprint != 0:
            await self._add_fingerprint(fingerprint, content_id)
        return fingerprint

    def hamming_distance(self, fp1: int, fp2: int) -> int:
        """
        Calculate Hamming distance between two fingerprints.

        Args:
            fp1: First fingerprint
            fp2: Second fingerprint

        Returns:
            Number of differing bits
        """
        xor = fp1 ^ fp2
        return bin(xor).count("1")

    def _preprocess(self, text: str) -> str:
        """
        Preprocess text for SimHash.

        - Lowercase
        - Remove URLs
        - Remove mentions
        - Remove punctuation
        - Normalize whitespace
        """
        text = text.lower()

        # Remove URLs
        text = re.sub(r"https?://\S+", "", text)

        # Remove mentions
        text = re.sub(r"@\w+", "", text)

        # Remove punctuation (keep alphanumeric and spaces)
        text = re.sub(r"[^\w\s]", " ", text)

        # Normalize whitespace
        text = " ".join(text.split())

        return text

    def _generate_shingles(self, text: str, n: int = 3) -> list[str]:
        """
        Generate word n-grams (shingles) from text.

        Args:
            text: Preprocessed text
            n: Shingle size (default 3 words)

        Returns:
            List of shingles
        """
        words = text.split()
        if len(words) < n:
            return [text] if words else []

        return [" ".join(words[i : i + n]) for i in range(len(words) - n + 1)]

    def _hash_shingle(self, shingle: str) -> int:
        """
        Hash a shingle to a 64-bit integer.

        Uses xxhash for speed if available, falls back to hashlib.
        """
        try:
            import xxhash

            return xxhash.xxh64(shingle.encode()).intdigest()
        except ImportError:
            import hashlib

            return int(hashlib.md5(shingle.encode()).hexdigest(), 16) & (
                (1 << self.hash_bits) - 1
            )

    async def _find_similar(
        self, fingerprint: int
    ) -> tuple[Optional[str], int]:
        """
        Find a similar fingerprint in the index.

        Uses bit manipulation for efficient search in local mode.
        For Redis, uses sorted sets with fingerprint prefixes.

        Returns:
            Tuple of (content_id, hamming_distance) or (None, 0)
        """
        if self._local_index is not None:
            # Local mode: linear scan (acceptable for smaller datasets)
            min_distance = self.hash_bits + 1
            best_match = None

            for fp, content_id in self._local_index.items():
                distance = self.hamming_distance(fingerprint, fp)
                if distance <= self.threshold and distance < min_distance:
                    min_distance = distance
                    best_match = content_id
                    if distance == 0:
                        break  # Exact match

            return (best_match, min_distance) if best_match else (None, 0)

        # Redis mode: use approximate search with bit prefixes
        # For production, consider using a proper LSH implementation
        # This is a simplified version that stores by prefix blocks

        # Split fingerprint into blocks for approximate search
        block_size = 16
        blocks = []
        for i in range(0, self.hash_bits, block_size):
            block = (fingerprint >> i) & ((1 << block_size) - 1)
            blocks.append(block)

        # Search each block's bucket
        candidates = set()
        for i, block in enumerate(blocks):
            key = f"{self.INDEX_KEY}:block:{i}:{block}"
            members = await self.redis.smembers(key)
            candidates.update(members)

        # Check Hamming distance for candidates
        min_distance = self.hash_bits + 1
        best_match = None

        for candidate_key in candidates:
            candidate_key = (
                candidate_key.decode()
                if isinstance(candidate_key, bytes)
                else candidate_key
            )
            # Get stored fingerprint and content_id
            data = await self.redis.hget(f"{self.INDEX_KEY}:data", candidate_key)
            if data:
                stored_fp = int(data)
                distance = self.hamming_distance(fingerprint, stored_fp)
                if distance <= self.threshold and distance < min_distance:
                    min_distance = distance
                    best_match = candidate_key

        return (best_match, min_distance) if best_match else (None, 0)

    async def _add_fingerprint(self, fingerprint: int, content_id: str) -> None:
        """
        Add a fingerprint to the index.
        """
        if self._local_index is not None:
            self._local_index[fingerprint] = content_id
            return

        # Redis mode: index by block prefixes for approximate search
        block_size = 16
        pipeline = self.redis.pipeline()

        for i in range(0, self.hash_bits, block_size):
            block = (fingerprint >> i) & ((1 << block_size) - 1)
            key = f"{self.INDEX_KEY}:block:{i}:{block}"
            pipeline.sadd(key, content_id)

        # Store the fingerprint value
        pipeline.hset(f"{self.INDEX_KEY}:data", content_id, str(fingerprint))

        await pipeline.execute()

    async def get_stats(self) -> dict:
        """Get deduplicator statistics."""
        if self._local_index is not None:
            return {
                "index_size": len(self._local_index),
                "threshold": self.threshold,
                "hash_bits": self.hash_bits,
                "redis_enabled": False,
            }

        # Redis mode
        data_size = await self.redis.hlen(f"{self.INDEX_KEY}:data")
        return {
            "index_size": data_size,
            "threshold": self.threshold,
            "hash_bits": self.hash_bits,
            "redis_enabled": True,
        }

    async def clear(self) -> None:
        """Clear the index."""
        if self._local_index is not None:
            self._local_index.clear()
            return

        # Redis mode: delete all related keys
        keys = await self.redis.keys(f"{self.INDEX_KEY}:*")
        if keys:
            await self.redis.delete(*keys)


def simhash_fingerprint_to_hex(fingerprint: int) -> str:
    """Convert SimHash fingerprint to hex string."""
    return f"{fingerprint:016x}"


def hex_to_simhash_fingerprint(hex_str: str) -> int:
    """Convert hex string back to SimHash fingerprint."""
    return int(hex_str, 16)
