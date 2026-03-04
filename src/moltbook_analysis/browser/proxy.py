"""
Proxy rotation manager for browser automation.

Provides proxy rotation and health tracking for reliable crawling at scale.
"""

from __future__ import annotations

import asyncio
import random
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from moltbook_analysis.utils.logging import get_logger

logger = get_logger(__name__)


@dataclass
class ProxyInfo:
    """Information about a single proxy."""

    url: str  # format: protocol://user:pass@host:port or protocol://host:port
    protocol: str = "http"  # http, https, socks5
    requests_count: int = 0
    failures_count: int = 0
    last_used: Optional[datetime] = None
    last_failure: Optional[datetime] = None
    is_healthy: bool = True
    cooldown_until: Optional[datetime] = None

    @property
    def failure_rate(self) -> float:
        """Calculate failure rate."""
        total = self.requests_count + self.failures_count
        return self.failures_count / total if total > 0 else 0.0

    def mark_used(self) -> None:
        """Mark proxy as used."""
        self.requests_count += 1
        self.last_used = datetime.now(timezone.utc)

    def mark_failed(self, cooldown_seconds: int = 60) -> None:
        """Mark proxy as failed."""
        self.failures_count += 1
        self.last_failure = datetime.now(timezone.utc)

        # Put proxy in cooldown if failure rate is high
        if self.failure_rate > 0.3:
            self.cooldown_until = datetime.now(timezone.utc)
            self.is_healthy = False

    def is_available(self) -> bool:
        """Check if proxy is available for use."""
        if not self.is_healthy:
            # Check if cooldown has passed
            if self.cooldown_until and datetime.now(timezone.utc) > self.cooldown_until:
                self.is_healthy = True
                self.cooldown_until = None
            else:
                return False
        return True


class ProxyRotator:
    """
    Manages proxy rotation for crawling.

    Features:
    - Round-robin and random rotation strategies
    - Proxy health tracking
    - Automatic cooldown for failing proxies
    - Rate limiting per proxy
    """

    def __init__(
        self,
        proxies: list[str] | None = None,
        proxy_file: Path | None = None,
        rotation_strategy: str = "round_robin",  # round_robin, random, least_used
        requests_per_proxy: int = 100,  # Max requests before rotating
        cooldown_seconds: int = 60,  # Cooldown time for failed proxies
    ) -> None:
        """
        Initialize the proxy rotator.

        Args:
            proxies: List of proxy URLs
            proxy_file: Path to file with proxies (one per line)
            rotation_strategy: How to select next proxy
            requests_per_proxy: Max requests per proxy before forced rotation
            cooldown_seconds: Cooldown time for failed proxies
        """
        self.rotation_strategy = rotation_strategy
        self.requests_per_proxy = requests_per_proxy
        self.cooldown_seconds = cooldown_seconds

        self._proxies: list[ProxyInfo] = []
        self._current_index = 0
        self._lock = asyncio.Lock()

        # Load proxies
        if proxies:
            self._add_proxies(proxies)
        if proxy_file:
            self._load_from_file(proxy_file)

        logger.info(
            "Proxy rotator initialized",
            proxy_count=len(self._proxies),
            strategy=rotation_strategy,
        )

    def _add_proxies(self, proxy_urls: list[str]) -> None:
        """Add proxies from list."""
        for url in proxy_urls:
            url = url.strip()
            if not url or url.startswith("#"):
                continue

            # Parse protocol from URL
            protocol = "http"
            if url.startswith("socks5://"):
                protocol = "socks5"
            elif url.startswith("https://"):
                protocol = "https"

            self._proxies.append(ProxyInfo(url=url, protocol=protocol))

    def _load_from_file(self, path: Path) -> None:
        """Load proxies from file."""
        if not path.exists():
            logger.warning("Proxy file not found", path=str(path))
            return

        try:
            with open(path, "r") as f:
                proxy_urls = f.readlines()
            self._add_proxies(proxy_urls)
            logger.info("Loaded proxies from file", count=len(proxy_urls), path=str(path))
        except Exception as e:
            logger.error("Failed to load proxy file", error=str(e))

    async def get_proxy(self) -> Optional[str]:
        """
        Get next proxy based on rotation strategy.

        Returns:
            Proxy URL or None if no proxies available
        """
        if not self._proxies:
            return None

        async with self._lock:
            available = [p for p in self._proxies if p.is_available()]

            if not available:
                # All proxies in cooldown, wait for one
                logger.warning("All proxies in cooldown")
                return None

            if self.rotation_strategy == "random":
                proxy = random.choice(available)

            elif self.rotation_strategy == "least_used":
                proxy = min(available, key=lambda p: p.requests_count)

            else:  # round_robin
                # Find next available proxy from current position
                start = self._current_index
                for _ in range(len(self._proxies)):
                    proxy = self._proxies[self._current_index]
                    self._current_index = (self._current_index + 1) % len(self._proxies)

                    if proxy.is_available():
                        break
                else:
                    proxy = available[0]

            proxy.mark_used()

            # Force rotation if too many requests on single proxy
            if proxy.requests_count >= self.requests_per_proxy:
                proxy.requests_count = 0  # Reset for next cycle

            return proxy.url

    async def report_success(self, proxy_url: str) -> None:
        """Report successful request."""
        async with self._lock:
            for proxy in self._proxies:
                if proxy.url == proxy_url:
                    # Already marked in get_proxy
                    break

    async def report_failure(self, proxy_url: str) -> None:
        """Report failed request."""
        async with self._lock:
            for proxy in self._proxies:
                if proxy.url == proxy_url:
                    proxy.mark_failed(self.cooldown_seconds)
                    logger.warning(
                        "Proxy failure reported",
                        proxy=proxy_url[:30],
                        failure_rate=f"{proxy.failure_rate:.1%}",
                    )
                    break

    def get_stats(self) -> dict:
        """Get proxy statistics."""
        available = sum(1 for p in self._proxies if p.is_available())
        total_requests = sum(p.requests_count for p in self._proxies)
        total_failures = sum(p.failures_count for p in self._proxies)

        return {
            "total_proxies": len(self._proxies),
            "available_proxies": available,
            "unhealthy_proxies": len(self._proxies) - available,
            "total_requests": total_requests,
            "total_failures": total_failures,
            "overall_failure_rate": total_failures / (total_requests + total_failures)
            if (total_requests + total_failures) > 0
            else 0,
        }

    @property
    def has_proxies(self) -> bool:
        """Check if any proxies are configured."""
        return len(self._proxies) > 0

    def __len__(self) -> int:
        """Return number of proxies."""
        return len(self._proxies)
