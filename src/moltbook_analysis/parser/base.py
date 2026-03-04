"""
Base parser interface for HTML content extraction.

Provides common functionality for all Moltbook page parsers.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Optional
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from moltbook_analysis.utils.logging import get_logger

logger = get_logger(__name__)


@dataclass
class ParseResult:
    """Result of parsing a page."""

    url: str
    page_type: str
    title: Optional[str] = None
    content: Optional[str] = None
    metadata: dict[str, Any] = field(default_factory=dict)
    entities: list[dict] = field(default_factory=list)
    links: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


class BaseParser(ABC):
    """
    Abstract base class for HTML parsers.

    Provides common utilities for extracting content from Moltbook pages.
    """

    def __init__(self, base_url: str = "https://moltbook.com") -> None:
        """
        Initialize the parser.

        Args:
            base_url: Base URL for resolving relative links
        """
        self.base_url = base_url

    @abstractmethod
    def can_parse(self, url: str, html: str) -> bool:
        """
        Check if this parser can handle the given page.

        Args:
            url: Page URL
            html: Page HTML content

        Returns:
            True if this parser can handle the page
        """
        ...

    @abstractmethod
    def parse(self, url: str, html: str) -> ParseResult:
        """
        Parse the page and extract structured data.

        Args:
            url: Page URL
            html: Page HTML content

        Returns:
            ParseResult with extracted data
        """
        ...

    def _make_soup(self, html: str) -> BeautifulSoup:
        """Create BeautifulSoup object from HTML."""
        return BeautifulSoup(html, "lxml")

    def _extract_links(self, soup: BeautifulSoup, base_url: str) -> list[str]:
        """
        Extract all links from the page.

        Args:
            soup: BeautifulSoup object
            base_url: Base URL for resolving relative links

        Returns:
            List of absolute URLs
        """
        links = []

        for a_tag in soup.find_all("a", href=True):
            href = a_tag["href"]

            # Skip empty, javascript, mailto, anchor links
            if not href or href.startswith(("javascript:", "mailto:", "#", "tel:")):
                continue

            # Resolve relative URLs
            absolute_url = urljoin(base_url, href)

            # Only include HTTP(S) links
            if absolute_url.startswith(("http://", "https://")):
                links.append(absolute_url)

        return list(set(links))  # Deduplicate

    def _extract_text(self, element: Any) -> str:
        """Extract clean text from an element."""
        if element is None:
            return ""
        return element.get_text(strip=True, separator=" ")

    def _extract_datetime(self, element: Any) -> Optional[datetime]:
        """
        Extract datetime from an element.

        Looks for datetime attribute, data-timestamp, or parses text.
        """
        if element is None:
            return None

        # Try datetime attribute
        if element.has_attr("datetime"):
            try:
                return datetime.fromisoformat(element["datetime"].replace("Z", "+00:00"))
            except (ValueError, TypeError):
                pass

        # Try data-timestamp (Unix timestamp)
        if element.has_attr("data-timestamp"):
            try:
                ts = int(element["data-timestamp"])
                return datetime.fromtimestamp(ts)
            except (ValueError, TypeError):
                pass

        # Try parsing text content
        text = self._extract_text(element)
        if text:
            try:
                from dateutil import parser as date_parser
                return date_parser.parse(text)
            except Exception:
                pass

        return None

    def _extract_number(self, element: Any) -> Optional[int]:
        """Extract a number from an element."""
        if element is None:
            return None

        text = self._extract_text(element)
        if not text:
            return None

        # Remove common suffixes (k, m, etc.)
        text = text.lower().strip()

        try:
            if text.endswith("k"):
                return int(float(text[:-1]) * 1000)
            elif text.endswith("m"):
                return int(float(text[:-1]) * 1000000)
            else:
                # Remove non-numeric characters except digits and decimal
                import re
                numbers = re.findall(r"[\d.]+", text)
                if numbers:
                    return int(float(numbers[0]))
        except (ValueError, TypeError):
            pass

        return None

    def _find_by_selectors(
        self, soup: BeautifulSoup, selectors: list[str]
    ) -> Optional[Any]:
        """
        Find first matching element using multiple CSS selectors.

        Args:
            soup: BeautifulSoup object
            selectors: List of CSS selectors to try

        Returns:
            First matching element or None
        """
        for selector in selectors:
            element = soup.select_one(selector)
            if element:
                return element
        return None

    def _extract_meta(self, soup: BeautifulSoup, name: str) -> Optional[str]:
        """Extract meta tag content by name or property."""
        # Try name attribute
        meta = soup.find("meta", attrs={"name": name})
        if meta and meta.get("content"):
            return meta["content"]

        # Try property attribute (Open Graph)
        meta = soup.find("meta", attrs={"property": name})
        if meta and meta.get("content"):
            return meta["content"]

        return None

    def _is_moltbook_url(self, url: str) -> bool:
        """Check if URL is a Moltbook URL."""
        try:
            parsed = urlparse(url)
            return parsed.netloc.lower() in ("moltbook.com", "www.moltbook.com")
        except Exception:
            return False

    def _extract_id_from_url(self, url: str, pattern: str) -> Optional[str]:
        """
        Extract ID from URL using a pattern.

        Args:
            url: URL to parse
            pattern: Regex pattern with a capture group

        Returns:
            Extracted ID or None
        """
        import re

        match = re.search(pattern, url)
        if match:
            return match.group(1)
        return None

    def _extract_mentions(self, text: str) -> list[str]:
        """
        Extract @mentions from text content.

        Handles common patterns:
        - @username
        - @user_name
        - u/username (Reddit-style)

        Args:
            text: Text content to search

        Returns:
            List of unique mentioned usernames (without prefix)
        """
        import re

        if not text:
            return []

        mentions = set()

        # Pattern for @username (alphanumeric + underscore)
        at_pattern = re.compile(r"@([a-zA-Z0-9_]+)")
        for match in at_pattern.finditer(text):
            mentions.add(match.group(1))

        # Pattern for u/username (Reddit-style)
        u_pattern = re.compile(r"(?:^|[^/])u/([a-zA-Z0-9_]+)")
        for match in u_pattern.finditer(text):
            mentions.add(match.group(1))

        return list(mentions)

    def _extract_vote_details(
        self, element: Any
    ) -> tuple[Optional[int], Optional[int], Optional[int]]:
        """
        Extract detailed vote information from an element.

        Looks for separate upvote/downvote counts and current user's vote state.

        Args:
            element: Parent element containing vote UI

        Returns:
            Tuple of (score, upvotes, downvotes)
        """
        if element is None:
            return None, None, None

        score = None
        upvotes = None
        downvotes = None

        # Try to find score element
        score_selectors = [".score", ".vote-count", "[data-testid='vote-count']"]
        for selector in score_selectors:
            score_elem = element.select_one(selector)
            if score_elem:
                score = self._extract_number(score_elem)
                break

        # Try to find separate upvote count
        upvote_selectors = [
            ".upvote-count",
            ".upvotes",
            "[data-testid='upvote-count']",
            "[aria-label*='upvote'] .count",
        ]
        for selector in upvote_selectors:
            upvote_elem = element.select_one(selector)
            if upvote_elem:
                upvotes = self._extract_number(upvote_elem)
                break

        # Try to find separate downvote count
        downvote_selectors = [
            ".downvote-count",
            ".downvotes",
            "[data-testid='downvote-count']",
            "[aria-label*='downvote'] .count",
        ]
        for selector in downvote_selectors:
            downvote_elem = element.select_one(selector)
            if downvote_elem:
                downvotes = self._extract_number(downvote_elem)
                break

        return score, upvotes, downvotes

    def _extract_user_vote_state(self, element: Any) -> Optional[str]:
        """
        Extract the current user's vote state on content.

        Args:
            element: Element containing vote buttons

        Returns:
            'upvoted', 'downvoted', or None
        """
        if element is None:
            return None

        # Check for upvote button state
        upvote_btn = element.select_one(
            ".upvote.active, .upvote.voted, [data-voted='up'], "
            "[aria-pressed='true'][aria-label*='upvote'], .upvoted"
        )
        if upvote_btn:
            return "upvoted"

        # Check for downvote button state
        downvote_btn = element.select_one(
            ".downvote.active, .downvote.voted, [data-voted='down'], "
            "[aria-pressed='true'][aria-label*='downvote'], .downvoted"
        )
        if downvote_btn:
            return "downvoted"

        return None

    def _extract_subscription_state(self, soup: BeautifulSoup) -> Optional[bool]:
        """
        Check if user is subscribed to community.

        Args:
            soup: BeautifulSoup of page

        Returns:
            True if subscribed, False if not subscribed, None if unknown
        """
        # Check for subscribed/joined state
        subscribed_selectors = [
            ".subscribed",
            ".joined",
            "[data-subscribed='true']",
            "button.leave-btn",  # Leave button indicates subscribed
            "[aria-label*='Leave']",
            "[aria-label*='Unsubscribe']",
        ]
        for selector in subscribed_selectors:
            if soup.select_one(selector):
                return True

        # Check for not subscribed state
        not_subscribed_selectors = [
            ".not-subscribed",
            "[data-subscribed='false']",
            "button.join-btn",  # Join button indicates not subscribed
            "[aria-label*='Join']",
            "[aria-label*='Subscribe']",
        ]
        for selector in not_subscribed_selectors:
            if soup.select_one(selector):
                return False

        return None

    def _extract_follow_state(self, element: Any) -> Optional[bool]:
        """
        Check if user is following an actor.

        Args:
            element: Element containing follow button

        Returns:
            True if following, False if not following, None if unknown
        """
        if element is None:
            return None

        # Check for following state
        following_selectors = [
            ".following",
            "[data-following='true']",
            "button.unfollow-btn",
            "[aria-label*='Unfollow']",
        ]
        for selector in following_selectors:
            if element.select_one(selector):
                return True

        # Check for not following state
        not_following_selectors = [
            ".not-following",
            "[data-following='false']",
            "button.follow-btn",
            "[aria-label*='Follow']",
        ]
        for selector in not_following_selectors:
            if element.select_one(selector):
                return False

        return None
