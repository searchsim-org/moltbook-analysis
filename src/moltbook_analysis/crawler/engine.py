"""
Core crawler engine with async worker pool and lifecycle management.

Architecture:
- Uses aiohttp for high-concurrency HTTP requests
- Coordinates with frontier for URL management
- Integrates rate limiting and robots.txt compliance
- Supports graceful shutdown and checkpointing
"""

from __future__ import annotations

import asyncio
import signal
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import TYPE_CHECKING, Callable, Optional

import aiohttp

from moltbook_analysis.crawler.checkpoint import CheckpointManager
from moltbook_analysis.crawler.rate_limiter import RateLimiter
from moltbook_analysis.crawler.robots import RobotsChecker
from moltbook_analysis.frontier.manager import CrawlContext, FrontierManager
from moltbook_analysis.schema.crawl_observation import CrawlObservation
from moltbook_analysis.utils.hashing import hash_content
from moltbook_analysis.utils.logging import get_logger

if TYPE_CHECKING:
    from moltbook_analysis.config import CrawlerSettings
    from moltbook_analysis.storage import StorageManager

logger = get_logger(__name__)


class CrawlerState(Enum):
    """Crawler lifecycle states."""

    IDLE = "idle"
    STARTING = "starting"
    RUNNING = "running"
    PAUSED = "paused"
    STOPPING = "stopping"
    STOPPED = "stopped"


@dataclass
class CrawlStats:
    """Real-time crawl statistics."""

    urls_crawled: int = 0
    urls_failed: int = 0
    bytes_downloaded: int = 0
    pages_parsed: int = 0
    start_time: Optional[datetime] = None
    last_checkpoint: Optional[datetime] = None

    @property
    def crawl_rate(self) -> float:
        """Pages per second."""
        if not self.start_time:
            return 0.0
        elapsed = (datetime.now(timezone.utc) - self.start_time).total_seconds()
        return self.urls_crawled / elapsed if elapsed > 0 else 0.0

    @property
    def elapsed_seconds(self) -> float:
        """Elapsed time in seconds."""
        if not self.start_time:
            return 0.0
        return (datetime.now(timezone.utc) - self.start_time).total_seconds()


@dataclass
class CrawlResult:
    """Result of crawling a single URL."""

    url: str
    status_code: int
    content: Optional[str] = None
    content_type: Optional[str] = None
    content_length: int = 0
    response_time_ms: float = 0
    error: Optional[str] = None
    links: list[str] = field(default_factory=list)
    observation: Optional[CrawlObservation] = None


class CrawlerEngine:
    """
    Main crawler engine coordinating async workers, frontier, and storage.

    Features:
    - Async worker pool with configurable concurrency
    - Graceful shutdown with checkpoint saving
    - Signal handling (SIGINT, SIGTERM)
    - Automatic rate limiting per domain
    - robots.txt compliance
    """

    def __init__(
        self,
        settings: CrawlerSettings,
        frontier: FrontierManager,
        storage: Optional[StorageManager] = None,
        checkpoint_dir: Optional[str] = None,
        on_page_crawled: Optional[Callable[[CrawlResult], None]] = None,
    ) -> None:
        """
        Initialize the crawler engine.

        Args:
            settings: Crawler configuration
            frontier: URL frontier manager
            storage: Optional storage manager
            checkpoint_dir: Directory for checkpoints
            on_page_crawled: Callback for each crawled page
        """
        self.settings = settings
        self.frontier = frontier
        self.storage = storage
        self.on_page_crawled = on_page_crawled

        # Initialize components
        self.rate_limiter = RateLimiter(
            default_rate=settings.requests_per_second,
            default_crawl_delay=settings.default_crawl_delay,
        )
        self.robots = RobotsChecker(
            user_agent=settings.user_agent,
            respect_robots=settings.respect_robots_txt,
        )

        if checkpoint_dir:
            from pathlib import Path
            self.checkpoint_manager = CheckpointManager(Path(checkpoint_dir))
        else:
            self.checkpoint_manager = None

        # State
        self.state = CrawlerState.IDLE
        self.stats = CrawlStats()
        self._workers: list[asyncio.Task] = []
        self._session: Optional[aiohttp.ClientSession] = None
        self._shutdown_event = asyncio.Event()
        self._pause_event = asyncio.Event()
        self._pause_event.set()  # Not paused initially

        logger.info(
            "Crawler engine initialized",
            concurrency=settings.max_concurrency,
            user_agent=settings.user_agent,
        )

    async def start(self) -> None:
        """Start the crawler engine."""
        logger.info("Starting crawler engine", concurrency=self.settings.max_concurrency)

        self.state = CrawlerState.STARTING
        self.stats.start_time = datetime.now(timezone.utc)

        # Setup signal handlers
        try:
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGINT, signal.SIGTERM):
                loop.add_signal_handler(sig, self._handle_shutdown_signal)
        except (NotImplementedError, ValueError):
            # Signal handlers not supported (e.g., Windows)
            pass

        # Create HTTP session with connection pooling
        connector = aiohttp.TCPConnector(
            limit=self.settings.max_concurrency,
            limit_per_host=self.settings.max_per_host,
            ttl_dns_cache=300,
            enable_cleanup_closed=True,
        )
        timeout = aiohttp.ClientTimeout(
            total=self.settings.request_timeout,
            connect=self.settings.connect_timeout,
        )
        self._session = aiohttp.ClientSession(
            connector=connector,
            timeout=timeout,
            headers={"User-Agent": self.settings.user_agent},
        )

        self.state = CrawlerState.RUNNING

        # Spawn worker tasks
        self._workers = [
            asyncio.create_task(self._worker(i), name=f"crawler-worker-{i}")
            for i in range(self.settings.max_concurrency)
        ]

        # Start checkpoint task
        checkpoint_task = asyncio.create_task(self._checkpoint_loop())

        # Wait for completion or shutdown
        try:
            await self._shutdown_event.wait()
        finally:
            checkpoint_task.cancel()
            try:
                await checkpoint_task
            except asyncio.CancelledError:
                pass

    async def stop(self, save_checkpoint: bool = True) -> None:
        """
        Gracefully stop the crawler.

        Args:
            save_checkpoint: Whether to save final checkpoint
        """
        if self.state == CrawlerState.STOPPED:
            return

        logger.info("Stopping crawler engine")
        self.state = CrawlerState.STOPPING

        # Cancel workers
        for worker in self._workers:
            worker.cancel()
        await asyncio.gather(*self._workers, return_exceptions=True)
        self._workers.clear()

        # Close HTTP session
        if self._session:
            await self._session.close()
            self._session = None

        # Close robots checker
        await self.robots.close()

        # Save checkpoint
        if save_checkpoint and self.checkpoint_manager:
            await self._save_checkpoint()

        self.state = CrawlerState.STOPPED
        self._shutdown_event.set()

        logger.info(
            "Crawler stopped",
            urls_crawled=self.stats.urls_crawled,
            elapsed=self.stats.elapsed_seconds,
        )

    async def pause(self) -> None:
        """Pause the crawler."""
        logger.info("Pausing crawler")
        self.state = CrawlerState.PAUSED
        self._pause_event.clear()

    async def resume(self) -> None:
        """Resume a paused crawler."""
        logger.info("Resuming crawler")
        self.state = CrawlerState.RUNNING
        self._pause_event.set()

    async def _worker(self, worker_id: int) -> None:
        """Worker coroutine that processes URLs from the frontier."""
        logger.debug("Worker started", worker_id=worker_id)

        while self.state in (CrawlerState.RUNNING, CrawlerState.PAUSED):
            try:
                # Wait if paused
                await self._pause_event.wait()

                # Get next URL from frontier
                context = await self.frontier.get_next()
                if context is None:
                    # Queue empty, wait and retry
                    await asyncio.sleep(0.5)
                    continue

                # Process the URL
                result = await self._process_url(context)

                # Handle result
                if result:
                    await self._handle_result(context, result)

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.exception("Worker error", worker_id=worker_id, error=str(e))
                await asyncio.sleep(1)  # Brief pause on error

        logger.debug("Worker stopped", worker_id=worker_id)

    async def _process_url(self, context: CrawlContext) -> Optional[CrawlResult]:
        """Process a single URL through the crawl pipeline."""
        url = context.url

        # Check robots.txt
        if not await self.robots.is_allowed(url):
            await self.frontier.stats.increment("robots_filtered")
            logger.debug("URL blocked by robots.txt", url=url)
            return None

        # Get crawl delay from robots.txt
        crawl_delay = await self.robots.get_crawl_delay(url)
        if crawl_delay:
            await self.rate_limiter.set_crawl_delay(context.domain or "", crawl_delay)

        # Wait for rate limit
        await self.rate_limiter.acquire(url)

        # Fetch the page
        start_time = time.monotonic()

        try:
            async with self._session.get(url) as response:
                response_time = (time.monotonic() - start_time) * 1000

                # Check content type
                content_type = response.headers.get("Content-Type", "")
                is_html = any(
                    ct in content_type.lower()
                    for ct in self.settings.allowed_content_types
                )

                if not is_html:
                    return CrawlResult(
                        url=url,
                        status_code=response.status,
                        content_type=content_type,
                        response_time_ms=response_time,
                    )

                # Read content
                content = await response.text()
                content_length = len(content.encode("utf-8"))

                # Check size limit
                if content_length > self.settings.max_content_length:
                    return CrawlResult(
                        url=url,
                        status_code=response.status,
                        content_type=content_type,
                        content_length=content_length,
                        response_time_ms=response_time,
                        error="Content too large",
                    )

                # Extract links
                links = self._extract_links(content, url)

                # Create observation record
                observation = CrawlObservation.create(
                    url=url,
                    status=response.status,
                    content_type=content_type,
                    content_length=content_length,
                    response_hash=hash_content(content),
                    response_time_ms=response_time,
                )

                # Report success
                await self.rate_limiter.report_success(url)

                return CrawlResult(
                    url=url,
                    status_code=response.status,
                    content=content,
                    content_type=content_type,
                    content_length=content_length,
                    response_time_ms=response_time,
                    links=links,
                    observation=observation,
                )

        except aiohttp.ClientResponseError as e:
            await self.rate_limiter.report_error(url, is_rate_limit=(e.status == 429))
            return CrawlResult(
                url=url,
                status_code=e.status,
                response_time_ms=(time.monotonic() - start_time) * 1000,
                error=str(e),
            )

        except asyncio.TimeoutError:
            await self.rate_limiter.report_error(url)
            return CrawlResult(
                url=url,
                status_code=0,
                response_time_ms=(time.monotonic() - start_time) * 1000,
                error="Timeout",
            )

        except Exception as e:
            await self.rate_limiter.report_error(url)
            return CrawlResult(
                url=url,
                status_code=0,
                response_time_ms=(time.monotonic() - start_time) * 1000,
                error=str(e),
            )

    async def _handle_result(self, context: CrawlContext, result: CrawlResult) -> None:
        """Handle crawl result: update stats, add links, store data."""
        success = result.status_code == 200 and result.error is None

        # Update frontier
        await self.frontier.mark_complete(result.url, success=success)

        # Update stats
        if success:
            self.stats.urls_crawled += 1
            self.stats.bytes_downloaded += result.content_length
            self.stats.pages_parsed += 1

            # Add discovered links to frontier
            for link in result.links:
                content_type = self.frontier.infer_content_type(link)
                priority = self.frontier.get_priority_for_type(content_type)
                await self.frontier.add_url(
                    url=link,
                    priority=priority,
                    depth=context.depth + 1,
                    parent_url=result.url,
                    content_type=content_type,
                )
        else:
            self.stats.urls_failed += 1
            await self.frontier.stats.record_error(result.error or "unknown")

        # Callback
        if self.on_page_crawled:
            try:
                self.on_page_crawled(result)
            except Exception as e:
                logger.warning("Page callback error", error=str(e))

        # Store data if we have content
        if self.storage and success and result.content:
            try:
                # 1. Store raw HTML
                raw_path = await self.storage.store_raw(
                    content=result.content,
                    url=result.url,
                    content_type=result.content_type or "text/html",
                )

                # 2. Update observation with raw path
                if result.observation:
                    result.observation.set_raw_path(raw_path)
                    await self.storage.store_observation(result.observation)

                # 3. Parse and extract structured entities
                await self._parse_and_store(result.url, result.content)

            except Exception as e:
                logger.warning("Storage error", error=str(e))
        elif self.storage and result.observation:
            # Store observation even without content (for errors/non-HTML)
            try:
                await self.storage.store_observation(result.observation)
            except Exception as e:
                logger.warning("Storage error", error=str(e))

        # Check limits
        if self.settings.max_urls and self.stats.urls_crawled >= self.settings.max_urls:
            logger.info("Max URLs reached", limit=self.settings.max_urls)
            asyncio.create_task(self.stop())

    def _extract_links(self, html: str, base_url: str) -> list[str]:
        """Extract links from HTML content."""
        from urllib.parse import urljoin

        try:
            from bs4 import BeautifulSoup

            soup = BeautifulSoup(html, "lxml")
            links = []

            for a_tag in soup.find_all("a", href=True):
                href = a_tag["href"]

                # Skip empty, javascript, mailto links
                if not href or href.startswith(("javascript:", "mailto:", "#")):
                    continue

                # Resolve relative URLs
                absolute_url = urljoin(base_url, href)

                # Only include HTTP(S) links
                if absolute_url.startswith(("http://", "https://")):
                    links.append(absolute_url)

            return links

        except Exception as e:
            logger.debug("Link extraction error", error=str(e))
            return []

    async def _parse_and_store(self, url: str, html: str) -> None:
        """
        Parse HTML content and store extracted entities.

        Detects page type from URL and uses appropriate parser to extract
        structured data (communities, posts, comments, actors, edges).

        Args:
            url: Page URL
            html: Raw HTML content
        """
        import re

        from moltbook_analysis.parser.community import CommunityParser
        from moltbook_analysis.parser.post import PostParser
        from moltbook_analysis.parser.comment import CommentParser

        # Initialize parsers (could be cached, but keeping simple for now)
        parsers = [
            CommentParser(),  # Check comment first (more specific URL pattern)
            PostParser(),
            CommunityParser(),
        ]

        # Find matching parser
        parser = None
        for p in parsers:
            if p.can_parse(url, html):
                parser = p
                break

        if not parser:
            # Check for user profile pages
            if re.search(r"/u/([^/]+)/?$", url):
                logger.debug("User profile page, skipping structured parse", url=url)
                return
            logger.debug("No parser matched for URL", url=url)
            return

        # Parse the page
        try:
            result = parser.parse(url, html)
        except Exception as e:
            logger.warning("Parse failed", url=url, error=str(e))
            return

        if result.errors:
            for error in result.errors:
                logger.debug("Parse error", url=url, error=error)

        # Store extracted entities
        entities_stored = 0
        edges_stored = 0

        for entity in result.entities:
            if not entity:
                continue

            entity_type = entity.get("@type", entity.get("type", "unknown"))

            try:
                # Categorize by entity type for proper storage
                if entity_type in ("ss:Community", "community"):
                    # Store as metadata JSONL
                    await self.storage.store_metadata({
                        "@type": "ss:Community",
                        **entity,
                    })
                    entities_stored += 1

                elif entity_type in ("ss:ContentItem", "content_item", "post", "comment"):
                    # Store content items as metadata
                    await self.storage.store_metadata({
                        "@type": "ss:ContentItem",
                        **entity,
                    })
                    entities_stored += 1

                elif entity_type in ("ss:Edge", "edge"):
                    # Store edges as metadata
                    await self.storage.store_metadata({
                        "@type": "ss:Edge",
                        **entity,
                    })
                    edges_stored += 1

                elif entity_type == "post_preview":
                    # Post preview from community listing - store as lightweight record
                    await self.storage.store_metadata({
                        "@type": "ss:PostPreview",
                        **entity,
                    })
                    entities_stored += 1

                else:
                    # Generic entity
                    await self.storage.store_metadata(entity)
                    entities_stored += 1

            except Exception as e:
                logger.debug("Failed to store entity", type=entity_type, error=str(e))

        if entities_stored > 0 or edges_stored > 0:
            logger.info(
                "Parsed and stored entities",
                url=url,
                page_type=result.page_type,
                entities=entities_stored,
                edges=edges_stored,
            )

    def _handle_shutdown_signal(self) -> None:
        """Handle shutdown signals."""
        logger.info("Received shutdown signal")
        asyncio.create_task(self.stop())

    async def _checkpoint_loop(self) -> None:
        """Periodically save checkpoints."""
        if not self.checkpoint_manager:
            return

        interval = self.settings.checkpoint_interval_seconds

        while self.state in (CrawlerState.RUNNING, CrawlerState.PAUSED):
            await asyncio.sleep(interval)
            await self._save_checkpoint()

    async def _save_checkpoint(self) -> None:
        """Save current state for resume capability."""
        if not self.checkpoint_manager:
            return

        try:
            state = {
                "stats": {
                    "urls_crawled": self.stats.urls_crawled,
                    "urls_failed": self.stats.urls_failed,
                    "bytes_downloaded": self.stats.bytes_downloaded,
                    "start_time": self.stats.start_time.isoformat() if self.stats.start_time else None,
                },
                "frontier": await self.frontier.get_state(),
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
            await self.checkpoint_manager.save(state)
            self.stats.last_checkpoint = datetime.now(timezone.utc)
            logger.info("Checkpoint saved")

        except Exception as e:
            logger.error("Checkpoint save failed", error=str(e))

    async def restore_from_checkpoint(self) -> bool:
        """
        Restore state from latest checkpoint.

        Returns:
            True if checkpoint was restored
        """
        if not self.checkpoint_manager:
            return False

        state = await self.checkpoint_manager.load_latest()
        if not state:
            return False

        # Restore stats
        stats_data = state.get("stats", {})
        self.stats.urls_crawled = stats_data.get("urls_crawled", 0)
        self.stats.urls_failed = stats_data.get("urls_failed", 0)
        self.stats.bytes_downloaded = stats_data.get("bytes_downloaded", 0)

        # Restore frontier
        if "frontier" in state:
            await self.frontier.restore_state(state["frontier"])

        logger.info(
            "Checkpoint restored",
            urls_crawled=self.stats.urls_crawled,
        )
        return True

    async def get_status(self) -> dict:
        """Get current crawler status."""
        frontier_state = await self.frontier.get_state()
        rate_limiter_stats = await self.rate_limiter.get_stats()

        return {
            "state": self.state.value,
            "stats": {
                "urls_crawled": self.stats.urls_crawled,
                "urls_failed": self.stats.urls_failed,
                "bytes_downloaded": self.stats.bytes_downloaded,
                "crawl_rate": self.stats.crawl_rate,
                "elapsed_seconds": self.stats.elapsed_seconds,
            },
            "frontier": frontier_state,
            "rate_limiter": rate_limiter_stats,
            "workers": len(self._workers),
        }
