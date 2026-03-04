"""
URL deduplication utilities.

Provides URL normalization and deduplication tracking.
"""

from typing import Optional
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

from moltbook_analysis.frontier.bloom_filter import ScalableBloomFilter
from moltbook_analysis.utils.logging import get_logger

logger = get_logger(__name__)


class URLDeduplicator:
    """
    URL deduplication using Bloom filter.

    Combines URL normalization with Bloom filter for
    efficient duplicate detection.
    """

    # Common tracking parameters to remove
    TRACKING_PARAMS = {
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "utm_id",
        "fbclid",
        "gclid",
        "gclsrc",
        "dclid",
        "msclkid",
        "ref",
        "source",
        "ref_src",
        "ref_url",
        "_ga",
        "_gl",
        "mc_cid",
        "mc_eid",
    }

    def __init__(
        self,
        bloom_filter: ScalableBloomFilter,
        normalize: bool = True,
    ) -> None:
        """
        Initialize the URL deduplicator.

        Args:
            bloom_filter: Bloom filter for tracking seen URLs
            normalize: Whether to normalize URLs before checking
        """
        self.bloom = bloom_filter
        self.normalize = normalize
        self._seen_count = 0
        self._duplicate_count = 0

    async def is_seen(self, url: str) -> bool:
        """
        Check if URL has been seen before.

        Args:
            url: URL to check

        Returns:
            True if URL was already seen
        """
        if self.normalize:
            url = self.normalize_url(url)

        is_dup = await self.bloom.contains(url)

        if is_dup:
            self._duplicate_count += 1

        return is_dup

    async def mark_seen(self, url: str) -> bool:
        """
        Mark URL as seen.

        Args:
            url: URL to mark

        Returns:
            True if URL was new, False if duplicate
        """
        if self.normalize:
            url = self.normalize_url(url)

        was_seen = await self.bloom.contains(url)

        if not was_seen:
            await self.bloom.add(url)
            self._seen_count += 1
            return True

        self._duplicate_count += 1
        return False

    async def check_and_mark(self, url: str) -> tuple[bool, str]:
        """
        Check if URL is new and mark it if so.

        Args:
            url: URL to check

        Returns:
            Tuple of (is_new, normalized_url)
        """
        normalized = self.normalize_url(url) if self.normalize else url

        was_seen = await self.bloom.contains(normalized)

        if not was_seen:
            await self.bloom.add(normalized)
            self._seen_count += 1
            return (True, normalized)

        self._duplicate_count += 1
        return (False, normalized)

    async def check_batch(
        self, urls: list[str]
    ) -> list[tuple[str, bool]]:
        """
        Check multiple URLs efficiently.

        Args:
            urls: URLs to check

        Returns:
            List of (url, is_new) tuples
        """
        normalized = [
            self.normalize_url(url) if self.normalize else url for url in urls
        ]

        seen_flags = await self.bloom.contains_batch(normalized)

        results = []
        for url, is_seen in zip(normalized, seen_flags):
            results.append((url, not is_seen))

        return results

    def normalize_url(self, url: str) -> str:
        """
        Normalize URL for consistent deduplication.

        Normalizations applied:
        - Lowercase scheme and host
        - Remove default ports (80, 443)
        - Remove trailing slashes (except for root)
        - Sort query parameters
        - Remove fragments
        - Remove tracking parameters
        """
        try:
            parsed = urlparse(url)
        except Exception:
            return url

        # Lowercase scheme and host
        scheme = parsed.scheme.lower()
        host = parsed.netloc.lower()

        # Remove default ports
        if host.endswith(":80") and scheme == "http":
            host = host[:-3]
        elif host.endswith(":443") and scheme == "https":
            host = host[:-4]

        # Normalize path
        path = parsed.path
        if not path:
            path = "/"
        elif path != "/" and path.endswith("/"):
            path = path.rstrip("/")

        # Decode and re-encode path for consistency
        # (handles %20 vs + encoding differences)

        # Sort and filter query parameters
        query = parsed.query
        if query:
            params = parse_qs(query, keep_blank_values=True)
            # Remove tracking parameters
            params = {
                k: v
                for k, v in params.items()
                if k.lower() not in self.TRACKING_PARAMS
            }
            # Sort parameters
            if params:
                query = urlencode(sorted(params.items()), doseq=True)
            else:
                query = ""

        # Reconstruct URL without fragment
        normalized = urlunparse((scheme, host, path, "", query, ""))

        return normalized

    def extract_domain(self, url: str) -> str:
        """
        Extract domain from URL.

        Args:
            url: URL to extract domain from

        Returns:
            Domain string (e.g., "moltbook.com")
        """
        try:
            parsed = urlparse(url)
            host = parsed.netloc.lower()
            if ":" in host:
                host = host.split(":")[0]
            return host
        except Exception:
            return ""

    async def get_stats(self) -> dict:
        """Get deduplication statistics."""
        bloom_stats = await self.bloom.get_stats()
        return {
            "urls_seen": self._seen_count,
            "duplicates_detected": self._duplicate_count,
            "duplicate_rate": (
                self._duplicate_count / (self._seen_count + self._duplicate_count)
                if (self._seen_count + self._duplicate_count) > 0
                else 0
            ),
            "bloom_filter": bloom_stats,
        }
