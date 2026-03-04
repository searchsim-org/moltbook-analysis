"""
Browser manager for JavaScript-rendered content.

Supports both vanilla Playwright and Camoufox for stealth browsing.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Optional

from moltbook_analysis.utils.logging import get_logger

if TYPE_CHECKING:
    from moltbook_analysis.browser.proxy import ProxyRotator

logger = get_logger(__name__)


@dataclass
class BrowserConfig:
    """Configuration for browser instances."""

    headless: bool = True
    timeout_ms: int = 30000
    viewport_width: int = 1920
    viewport_height: int = 1080
    user_agent: Optional[str] = None
    proxy: Optional[str] = None
    locale: str = "en-US"
    timezone: Optional[str] = None
    block_images: bool = False
    block_media: bool = True
    use_stealth: bool = True  # Use Camoufox for stealth mode (default)
    disable_compression: bool = True  # Workaround for Camoufox brotli bug
    extra_config: dict[str, Any] = field(default_factory=dict)


@dataclass
class BrowserPage:
    """Wrapper for a browser page with extracted content."""

    url: str
    final_url: str  # After redirects
    html: str
    title: Optional[str] = None
    status_code: int = 200
    load_time_ms: float = 0
    screenshot: Optional[bytes] = None
    error: Optional[str] = None
    links: list[str] = field(default_factory=list)
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


class BrowserManager:
    """
    Async browser manager for web scraping.

    Features:
    - JavaScript rendering via Playwright
    - Optional Camoufox for stealth/anti-detection
    - Resource blocking
    - Link extraction
    - Proxy rotation support
    """

    def __init__(
        self,
        config: Optional[BrowserConfig] = None,
        proxy_rotator: Optional["ProxyRotator"] = None,
    ) -> None:
        """
        Initialize the browser manager.

        Args:
            config: Browser configuration
            proxy_rotator: Optional proxy rotator for cycling through proxies
        """
        self.config = config or BrowserConfig()
        self.proxy_rotator = proxy_rotator
        self._browser: Optional[Any] = None
        self._playwright: Optional[Any] = None
        self._lock = asyncio.Lock()
        self._page_count = 0
        self._current_proxy: Optional[str] = None

        logger.info(
            "Browser manager initialized",
            headless=self.config.headless,
            timeout=self.config.timeout_ms,
            stealth=self.config.use_stealth,
            proxy_rotation=proxy_rotator is not None,
        )

    async def start(self) -> None:
        """Start the browser instance."""
        async with self._lock:
            if self._browser is not None:
                return

            if self.config.use_stealth:
                await self._start_camoufox()
            else:
                await self._start_playwright()

            logger.info("Browser started", stealth=self.config.use_stealth)

    async def _start_playwright(self) -> None:
        """Start vanilla Playwright Firefox."""
        from playwright.async_api import async_playwright

        self._playwright = await async_playwright().start()

        launch_options: dict[str, Any] = {
            "headless": self.config.headless,
        }

        if self.config.proxy:
            launch_options["proxy"] = {"server": self.config.proxy}

        self._browser = await self._playwright.firefox.launch(**launch_options)

    async def _start_camoufox(self) -> None:
        """Start Camoufox for stealth browsing."""
        try:
            from camoufox.async_api import AsyncCamoufox
        except ImportError:
            logger.warning("Camoufox not available, falling back to Playwright")
            await self._start_playwright()
            return

        # Camoufox handles fingerprinting automatically
        config_to_use = self.config.extra_config if self.config.extra_config else None

        self._browser = await AsyncCamoufox(
            headless=self.config.headless,
            config=config_to_use,
        ).__aenter__()

    async def stop(self) -> None:
        """Stop the browser instance."""
        async with self._lock:
            if self._browser is not None:
                try:
                    if self.config.use_stealth:
                        await self._browser.__aexit__(None, None, None)
                    else:
                        await self._browser.close()
                except Exception as e:
                    logger.warning("Error closing browser", error=str(e))
                finally:
                    self._browser = None

            if self._playwright is not None:
                try:
                    await self._playwright.stop()
                except Exception:
                    pass
                finally:
                    self._playwright = None

            logger.info("Browser stopped", pages_fetched=self._page_count)

    async def fetch_page(
        self,
        url: str,
        wait_for: Optional[str] = None,
        wait_timeout_ms: int = 10000,
        wait_until: str = "networkidle",
        extract_links: bool = True,
        take_screenshot: bool = False,
    ) -> BrowserPage:
        """
        Fetch a page with JavaScript rendering.

        Args:
            url: URL to fetch
            wait_for: CSS selector to wait for before extracting
            wait_timeout_ms: Timeout for wait_for selector
            wait_until: Page load state to wait for (load, domcontentloaded, networkidle)
            extract_links: Extract all links from page
            take_screenshot: Take a screenshot

        Returns:
            BrowserPage with content
        """
        if self._browser is None:
            await self.start()

        start_time = asyncio.get_event_loop().time()
        page = None
        context = None
        proxy_url: Optional[str] = None

        try:
            # Get proxy from rotator if available
            if self.proxy_rotator:
                proxy_url = await self.proxy_rotator.get_proxy()
                if proxy_url:
                    logger.debug("Using proxy", proxy=proxy_url[:30])

            # Create context with proxy if using rotation
            # For Camoufox, we create a new context per proxy for isolation
            if proxy_url and not self.config.use_stealth:
                # Playwright: create context with proxy
                context = await self._browser.new_context(
                    proxy={"server": proxy_url},
                    viewport={
                        "width": self.config.viewport_width,
                        "height": self.config.viewport_height,
                    },
                )
                page = await context.new_page()
            elif proxy_url and self.config.use_stealth:
                # Camoufox: proxy support requires browser restart
                # For now, log warning - full proxy support requires browser recreation
                logger.warning(
                    "Proxy rotation with Camoufox requires browser restart. "
                    "Consider using --no-stealth for proxy rotation."
                )
                page = await self._browser.new_page()
            else:
                page = await self._browser.new_page()

            # Set default timeout
            page.set_default_timeout(self.config.timeout_ms)

            # Set viewport if not set via context
            if not context:
                await page.set_viewport_size({
                    "width": self.config.viewport_width,
                    "height": self.config.viewport_height,
                })

            # Workaround for Camoufox brotli decompression bug:
            # Request uncompressed content when using stealth mode
            if self.config.use_stealth and self.config.disable_compression:
                await page.set_extra_http_headers({
                    "Accept-Encoding": "identity",
                })

            # Block unnecessary resources if configured
            if self.config.block_images or self.config.block_media:
                await page.route("**/*", self._handle_route)

            # Navigate to URL
            response = await page.goto(url, wait_until=wait_until)
            status_code = response.status if response else 0

            # Wait for specific element if requested
            if wait_for:
                try:
                    await page.wait_for_selector(wait_for, timeout=wait_timeout_ms)
                except Exception:
                    logger.debug("Wait selector not found", selector=wait_for)

            # Brief pause for any final dynamic content
            await asyncio.sleep(0.3)

            # Extract content
            html = await page.content()
            title = await page.title()
            final_url = page.url

            # Extract links
            links = []
            if extract_links:
                links = await self._extract_links(page)

            # Screenshot
            screenshot = None
            if take_screenshot:
                screenshot = await page.screenshot(full_page=False)

            load_time = (asyncio.get_event_loop().time() - start_time) * 1000
            self._page_count += 1

            # Report success to proxy rotator
            if proxy_url and self.proxy_rotator:
                await self.proxy_rotator.report_success(proxy_url)

            return BrowserPage(
                url=url,
                final_url=final_url,
                html=html,
                title=title,
                status_code=status_code,
                load_time_ms=load_time,
                screenshot=screenshot,
                links=links,
            )

        except Exception as e:
            load_time = (asyncio.get_event_loop().time() - start_time) * 1000
            logger.warning("Page fetch failed", url=url, error=str(e))

            # Report failure to proxy rotator
            if proxy_url and self.proxy_rotator:
                await self.proxy_rotator.report_failure(proxy_url)

            return BrowserPage(
                url=url,
                final_url=url,
                html="",
                status_code=0,
                load_time_ms=load_time,
                error=str(e),
            )

        finally:
            if page:
                try:
                    await page.close()
                except Exception:
                    pass
            if context:
                try:
                    await context.close()
                except Exception:
                    pass

    async def _handle_route(self, route) -> None:
        """Handle route for blocking resources."""
        request = route.request
        resource_type = request.resource_type

        if self.config.block_images and resource_type == "image":
            await route.abort()
        elif self.config.block_media and resource_type in ("media", "font", "stylesheet"):
            await route.abort()
        else:
            await route.continue_()

    async def _extract_links(self, page) -> list[str]:
        """Extract all links from the page."""
        try:
            links = await page.evaluate("""
                () => {
                    const links = [];
                    document.querySelectorAll('a[href]').forEach(a => {
                        const href = a.href;
                        if (href && href.startsWith('http')) {
                            links.push(href);
                        }
                    });
                    return [...new Set(links)];
                }
            """)
            return links or []
        except Exception as e:
            logger.debug("Link extraction failed", error=str(e))
            return []

    async def __aenter__(self) -> "BrowserManager":
        """Async context manager entry."""
        await self.start()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        """Async context manager exit."""
        await self.stop()
