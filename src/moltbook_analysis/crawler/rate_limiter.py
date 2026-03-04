"""
Token bucket rate limiter with per-domain tracking.

Implements politeness delays and respects Crawl-Delay directives.
"""

import asyncio
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urlparse

from moltbook_analysis.utils.logging import get_logger

logger = get_logger(__name__)


@dataclass
class DomainBucket:
    """Token bucket for a single domain."""

    tokens: float
    last_update: float
    rate: float  # tokens per second
    capacity: float
    crawl_delay: Optional[float] = None
    last_request_time: float = 0

    def consume(self, current_time: float) -> tuple[bool, float]:
        """
        Try to consume a token, returning success and wait time.

        Returns:
            Tuple of (success, wait_time_seconds)
        """
        # Refill tokens based on elapsed time
        elapsed = current_time - self.last_update
        self.tokens = min(self.capacity, self.tokens + elapsed * self.rate)
        self.last_update = current_time

        # Check crawl delay
        if self.crawl_delay:
            time_since_last = current_time - self.last_request_time
            if time_since_last < self.crawl_delay:
                wait_time = self.crawl_delay - time_since_last
                return False, wait_time

        # Check tokens
        if self.tokens >= 1:
            self.tokens -= 1
            self.last_request_time = current_time
            return True, 0

        # Calculate wait time
        wait_time = (1 - self.tokens) / self.rate
        return False, wait_time


class RateLimiter:
    """
    Distributed rate limiter using per-domain token buckets.

    Features:
    - Per-domain rate limiting with token bucket algorithm
    - Respects robots.txt Crawl-Delay
    - Global rate limiting
    - Backoff on errors
    """

    def __init__(
        self,
        default_rate: float = 1.0,  # requests per second per domain
        default_capacity: float = 5.0,  # burst capacity
        global_rate_limit: float = 50.0,  # global requests per second
        default_crawl_delay: float = 2.0,  # default delay if none specified
    ) -> None:
        """
        Initialize the rate limiter.

        Args:
            default_rate: Default per-domain rate (requests/second)
            default_capacity: Default bucket capacity (burst size)
            global_rate_limit: Global rate limit across all domains
            default_crawl_delay: Default crawl delay in seconds
        """
        self.default_rate = default_rate
        self.default_capacity = default_capacity
        self.global_rate_limit = global_rate_limit
        self.default_crawl_delay = default_crawl_delay

        # Per-domain buckets
        self._domain_buckets: dict[str, DomainBucket] = {}

        # Global bucket
        self._global_bucket = DomainBucket(
            tokens=global_rate_limit,
            last_update=time.monotonic(),
            rate=global_rate_limit,
            capacity=global_rate_limit,
        )

        # Lock for thread safety
        self._lock = asyncio.Lock()

        logger.info(
            "Rate limiter initialized",
            default_rate=default_rate,
            global_rate=global_rate_limit,
            default_crawl_delay=default_crawl_delay,
        )

    async def acquire(self, url: str) -> float:
        """
        Acquire permission to make a request to the given URL.

        Blocks until rate limits allow the request.

        Args:
            url: URL to request

        Returns:
            Time waited in seconds
        """
        domain = self._extract_domain(url)
        total_wait = 0.0

        while True:
            async with self._lock:
                current_time = time.monotonic()

                # Check global rate limit
                global_ok, global_wait = self._global_bucket.consume(current_time)
                if not global_ok:
                    await asyncio.sleep(global_wait)
                    total_wait += global_wait
                    continue

                # Check domain rate limit
                bucket = self._get_or_create_bucket(domain)
                domain_ok, domain_wait = bucket.consume(current_time)

                if domain_ok:
                    return total_wait

                # Need to wait
                wait_time = max(domain_wait, 0.1)

            await asyncio.sleep(wait_time)
            total_wait += wait_time

    async def try_acquire(self, url: str, timeout: float = 0) -> bool:
        """
        Try to acquire permission without blocking.

        Args:
            url: URL to request
            timeout: Maximum time to wait (0 = no wait)

        Returns:
            True if acquired, False otherwise
        """
        domain = self._extract_domain(url)

        async with self._lock:
            current_time = time.monotonic()

            # Check global
            global_ok, _ = self._global_bucket.consume(current_time)
            if not global_ok:
                return False

            # Check domain
            bucket = self._get_or_create_bucket(domain)
            domain_ok, _ = bucket.consume(current_time)

            return domain_ok

    async def set_crawl_delay(self, domain: str, delay: float) -> None:
        """
        Set crawl delay for a domain (from robots.txt).

        Args:
            domain: Domain name
            delay: Delay in seconds
        """
        async with self._lock:
            bucket = self._get_or_create_bucket(domain)
            bucket.crawl_delay = delay
            logger.debug("Set crawl delay", domain=domain, delay=delay)

    async def report_error(self, url: str, is_rate_limit: bool = False) -> None:
        """
        Report an error for backoff handling.

        Args:
            url: URL that errored
            is_rate_limit: Whether error was a rate limit (429)
        """
        domain = self._extract_domain(url)

        async with self._lock:
            bucket = self._get_or_create_bucket(domain)

            if is_rate_limit:
                # Aggressive backoff for rate limits
                bucket.rate = max(0.1, bucket.rate * 0.5)
                if bucket.crawl_delay:
                    bucket.crawl_delay *= 2
                else:
                    bucket.crawl_delay = self.default_crawl_delay * 2
            else:
                # Mild backoff for other errors
                bucket.rate = max(0.1, bucket.rate * 0.8)

            logger.debug(
                "Rate limit adjusted after error",
                domain=domain,
                new_rate=bucket.rate,
                crawl_delay=bucket.crawl_delay,
            )

    async def report_success(self, url: str) -> None:
        """
        Report successful request (for adaptive rate limiting).

        Args:
            url: URL that succeeded
        """
        domain = self._extract_domain(url)

        async with self._lock:
            bucket = self._get_or_create_bucket(domain)

            # Gradually recover rate
            if bucket.rate < self.default_rate:
                bucket.rate = min(self.default_rate, bucket.rate * 1.1)

    def _get_or_create_bucket(self, domain: str) -> DomainBucket:
        """Get or create a rate limit bucket for a domain."""
        if domain not in self._domain_buckets:
            self._domain_buckets[domain] = DomainBucket(
                tokens=self.default_capacity,
                last_update=time.monotonic(),
                rate=self.default_rate,
                capacity=self.default_capacity,
                crawl_delay=self.default_crawl_delay,
            )
        return self._domain_buckets[domain]

    def _extract_domain(self, url: str) -> str:
        """Extract domain from URL."""
        try:
            parsed = urlparse(url)
            return parsed.netloc.lower()
        except Exception:
            return "unknown"

    async def get_stats(self) -> dict:
        """Get rate limiter statistics."""
        async with self._lock:
            return {
                "global_tokens": self._global_bucket.tokens,
                "global_rate": self._global_bucket.rate,
                "domains_tracked": len(self._domain_buckets),
                "domain_stats": {
                    domain: {
                        "tokens": bucket.tokens,
                        "rate": bucket.rate,
                        "crawl_delay": bucket.crawl_delay,
                    }
                    for domain, bucket in self._domain_buckets.items()
                },
            }

    async def reset(self) -> None:
        """Reset all rate limiting state."""
        async with self._lock:
            self._domain_buckets.clear()
            self._global_bucket = DomainBucket(
                tokens=self.global_rate_limit,
                last_update=time.monotonic(),
                rate=self.global_rate_limit,
                capacity=self.global_rate_limit,
            )
