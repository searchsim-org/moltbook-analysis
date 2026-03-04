"""
robots.txt parser and compliance checker.

Fetches and caches robots.txt files, checks URL permissions.
"""

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import aiohttp

from moltbook_analysis.utils.logging import get_logger

logger = get_logger(__name__)


@dataclass
class RobotsEntry:
    """Cached robots.txt entry for a domain."""

    parser: RobotFileParser
    fetched_at: datetime
    crawl_delay: Optional[float] = None
    request_rate: Optional[float] = None
    sitemaps: list[str] = field(default_factory=list)
    fetch_error: Optional[str] = None


class RobotsChecker:
    """
    robots.txt compliance checker.

    Features:
    - Fetches and caches robots.txt per domain
    - Respects Crawl-Delay directive
    - Handles fetch errors gracefully
    - Thread-safe caching
    """

    DEFAULT_CACHE_TTL = timedelta(hours=24)
    FETCH_TIMEOUT = 10.0

    def __init__(
        self,
        user_agent: str,
        cache_ttl: timedelta = DEFAULT_CACHE_TTL,
        respect_robots: bool = True,
        allow_on_error: bool = True,  # Allow crawling if robots.txt fetch fails
    ) -> None:
        """
        Initialize the robots checker.

        Args:
            user_agent: User-Agent string for robots.txt matching
            cache_ttl: Cache time-to-live
            respect_robots: Whether to respect robots.txt
            allow_on_error: Allow crawling if robots.txt unavailable
        """
        self.user_agent = user_agent
        self.cache_ttl = cache_ttl
        self.respect_robots = respect_robots
        self.allow_on_error = allow_on_error

        # Cache of robots.txt entries by domain
        self._cache: dict[str, RobotsEntry] = {}
        self._lock = asyncio.Lock()

        # HTTP session (created on first use)
        self._session: Optional[aiohttp.ClientSession] = None

        logger.info(
            "Robots checker initialized",
            user_agent=user_agent,
            respect_robots=respect_robots,
        )

    async def is_allowed(self, url: str) -> bool:
        """
        Check if URL is allowed to be crawled.

        Args:
            url: URL to check

        Returns:
            True if crawling is allowed
        """
        if not self.respect_robots:
            return True

        try:
            parsed = urlparse(url)
            domain = f"{parsed.scheme}://{parsed.netloc}"
        except Exception:
            return self.allow_on_error

        # Get or fetch robots.txt
        entry = await self._get_robots_entry(domain)

        if entry is None:
            return self.allow_on_error

        if entry.fetch_error:
            return self.allow_on_error

        # Check with parser
        try:
            return entry.parser.can_fetch(self.user_agent, url)
        except Exception:
            return self.allow_on_error

    async def get_crawl_delay(self, url: str) -> Optional[float]:
        """
        Get crawl delay for URL's domain.

        Args:
            url: URL to check

        Returns:
            Crawl delay in seconds, or None if not specified
        """
        try:
            parsed = urlparse(url)
            domain = f"{parsed.scheme}://{parsed.netloc}"
        except Exception:
            return None

        entry = await self._get_robots_entry(domain)

        if entry is None:
            return None

        return entry.crawl_delay

    async def get_sitemaps(self, url: str) -> list[str]:
        """
        Get sitemap URLs for domain.

        Args:
            url: URL to check

        Returns:
            List of sitemap URLs
        """
        try:
            parsed = urlparse(url)
            domain = f"{parsed.scheme}://{parsed.netloc}"
        except Exception:
            return []

        entry = await self._get_robots_entry(domain)

        if entry is None:
            return []

        return entry.sitemaps

    async def _get_robots_entry(self, domain: str) -> Optional[RobotsEntry]:
        """Get cached or fetch new robots.txt entry."""
        async with self._lock:
            # Check cache
            if domain in self._cache:
                entry = self._cache[domain]
                age = datetime.now(timezone.utc) - entry.fetched_at

                if age < self.cache_ttl:
                    return entry

            # Need to fetch
            entry = await self._fetch_robots(domain)
            self._cache[domain] = entry

            return entry

    async def _fetch_robots(self, domain: str) -> RobotsEntry:
        """Fetch and parse robots.txt for domain."""
        robots_url = f"{domain}/robots.txt"

        logger.debug("Fetching robots.txt", domain=domain)

        # Create session if needed
        if self._session is None:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self.FETCH_TIMEOUT),
                headers={"User-Agent": self.user_agent},
            )

        parser = RobotFileParser()
        crawl_delay = None
        sitemaps = []
        fetch_error = None

        try:
            async with self._session.get(robots_url) as response:
                if response.status == 200:
                    content = await response.text()
                    parser.parse(content.splitlines())

                    # Extract crawl delay
                    try:
                        crawl_delay = parser.crawl_delay(self.user_agent)
                    except Exception:
                        pass

                    # Extract sitemaps
                    sitemaps = self._extract_sitemaps(content)

                    logger.debug(
                        "robots.txt parsed",
                        domain=domain,
                        crawl_delay=crawl_delay,
                        sitemaps=len(sitemaps),
                    )

                elif response.status == 404:
                    # No robots.txt - allow all
                    parser.allow_all = True
                    logger.debug("No robots.txt found", domain=domain)

                else:
                    # Other error - be conservative
                    fetch_error = f"HTTP {response.status}"
                    logger.warning(
                        "robots.txt fetch failed",
                        domain=domain,
                        status=response.status,
                    )

        except asyncio.TimeoutError:
            fetch_error = "timeout"
            logger.warning("robots.txt fetch timeout", domain=domain)

        except Exception as e:
            fetch_error = str(e)
            logger.warning("robots.txt fetch error", domain=domain, error=str(e))

        return RobotsEntry(
            parser=parser,
            fetched_at=datetime.now(timezone.utc),
            crawl_delay=crawl_delay,
            sitemaps=sitemaps,
            fetch_error=fetch_error,
        )

    def _extract_sitemaps(self, content: str) -> list[str]:
        """Extract sitemap URLs from robots.txt content."""
        sitemaps = []
        for line in content.splitlines():
            line = line.strip().lower()
            if line.startswith("sitemap:"):
                url = line[8:].strip()
                if url:
                    sitemaps.append(url)
        return sitemaps

    async def clear_cache(self) -> None:
        """Clear the robots.txt cache."""
        async with self._lock:
            self._cache.clear()

    async def close(self) -> None:
        """Close HTTP session."""
        if self._session:
            await self._session.close()
            self._session = None

    async def get_stats(self) -> dict:
        """Get cache statistics."""
        async with self._lock:
            return {
                "cached_domains": len(self._cache),
                "domains": list(self._cache.keys()),
                "errors": {
                    domain: entry.fetch_error
                    for domain, entry in self._cache.items()
                    if entry.fetch_error
                },
            }
