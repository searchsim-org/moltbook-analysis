"""
Crawl list manager for ordered URL crawling with progress tracking.

Provides persistent storage of prioritized URLs with status tracking.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Iterator, Optional

from moltbook_analysis.utils.logging import get_logger

logger = get_logger(__name__)


class URLStatus(str, Enum):
    """Status of a URL in the crawl list."""

    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"


class URLPriority(int, Enum):
    """Priority levels for URLs (lower = higher priority)."""

    CRITICAL = 0  # Must crawl first (community index pages)
    HIGH = 10  # Important pages (popular communities)
    MEDIUM = 50  # Regular content (posts)
    LOW = 100  # Less important (old content, deep links)
    LOWEST = 1000  # Background crawl


@dataclass
class CrawlURL:
    """A URL in the crawl list with metadata."""

    url: str
    priority: int = URLPriority.MEDIUM.value
    status: URLStatus = URLStatus.PENDING
    page_type: Optional[str] = None  # community, post, comment, user
    depth: int = 0
    discovered_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    crawled_at: Optional[datetime] = None
    parent_url: Optional[str] = None
    error: Optional[str] = None
    retry_count: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        data = asdict(self)
        data["status"] = self.status.value
        data["discovered_at"] = self.discovered_at.isoformat()
        data["crawled_at"] = self.crawled_at.isoformat() if self.crawled_at else None
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CrawlURL":
        """Create from dictionary."""
        data = data.copy()
        data["status"] = URLStatus(data["status"])
        data["discovered_at"] = datetime.fromisoformat(data["discovered_at"])
        if data.get("crawled_at"):
            data["crawled_at"] = datetime.fromisoformat(data["crawled_at"])
        return cls(**data)


class CrawlListManager:
    """
    Manages a prioritized list of URLs to crawl with persistence.

    Features:
    - Priority-based ordering
    - Persistent storage (JSONL format)
    - Progress tracking
    - Deduplication
    - Status management
    """

    def __init__(
        self,
        list_path: Path,
        auto_save: bool = True,
        save_interval: int = 100,
    ) -> None:
        """
        Initialize the crawl list manager.

        Args:
            list_path: Path to the crawl list file (JSONL)
            auto_save: Auto-save after modifications
            save_interval: Save after this many modifications
        """
        self.list_path = Path(list_path)
        self.auto_save = auto_save
        self.save_interval = save_interval

        self._urls: dict[str, CrawlURL] = {}  # url -> CrawlURL
        self._pending_order: list[str] = []  # Sorted pending URLs
        self._modifications = 0
        self._loaded = False

        logger.info("Crawl list manager initialized", path=str(list_path))

    def load(self) -> int:
        """
        Load the crawl list from disk.

        Returns:
            Number of URLs loaded
        """
        if not self.list_path.exists():
            logger.info("No existing crawl list found, starting fresh")
            self._loaded = True
            return 0

        count = 0
        try:
            with open(self.list_path, "r") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        data = json.loads(line)
                        crawl_url = CrawlURL.from_dict(data)
                        self._urls[crawl_url.url] = crawl_url
                        count += 1
                    except Exception as e:
                        logger.warning("Failed to parse URL entry", error=str(e))

            # Rebuild pending order
            self._rebuild_pending_order()
            self._loaded = True

            logger.info(
                "Crawl list loaded",
                total=count,
                pending=len(self._pending_order),
            )
            return count

        except Exception as e:
            logger.error("Failed to load crawl list", error=str(e))
            self._loaded = True
            return 0

    def save(self, force: bool = False) -> None:
        """
        Save the crawl list to disk.

        Args:
            force: Force save even if below interval
        """
        if not force and self._modifications < self.save_interval:
            return

        try:
            # Ensure directory exists
            self.list_path.parent.mkdir(parents=True, exist_ok=True)

            # Write all URLs
            with open(self.list_path, "w") as f:
                for crawl_url in self._urls.values():
                    f.write(json.dumps(crawl_url.to_dict()) + "\n")

            self._modifications = 0
            logger.debug("Crawl list saved", total=len(self._urls))

        except Exception as e:
            logger.error("Failed to save crawl list", error=str(e))

    def add_url(
        self,
        url: str,
        priority: int = URLPriority.MEDIUM.value,
        page_type: Optional[str] = None,
        depth: int = 0,
        parent_url: Optional[str] = None,
        metadata: Optional[dict[str, Any]] = None,
    ) -> bool:
        """
        Add a URL to the crawl list.

        Args:
            url: URL to add
            priority: Priority (lower = higher)
            page_type: Type of page
            depth: Crawl depth
            parent_url: Parent URL that discovered this
            metadata: Additional metadata

        Returns:
            True if added, False if already exists
        """
        if url in self._urls:
            # Update priority if new one is higher
            existing = self._urls[url]
            if priority < existing.priority and existing.status == URLStatus.PENDING:
                existing.priority = priority
                self._rebuild_pending_order()
                self._maybe_save()
            return False

        crawl_url = CrawlURL(
            url=url,
            priority=priority,
            page_type=page_type,
            depth=depth,
            parent_url=parent_url,
            metadata=metadata or {},
        )
        self._urls[url] = crawl_url
        self._insert_pending(url, priority)
        self._maybe_save()

        return True

    def add_urls(
        self,
        urls: list[tuple[str, int]],  # (url, priority)
        page_type: Optional[str] = None,
        depth: int = 0,
        parent_url: Optional[str] = None,
    ) -> int:
        """
        Add multiple URLs efficiently.

        Args:
            urls: List of (url, priority) tuples
            page_type: Type of pages
            depth: Crawl depth
            parent_url: Parent URL

        Returns:
            Number of new URLs added
        """
        added = 0
        for url, priority in urls:
            if self.add_url(
                url=url,
                priority=priority,
                page_type=page_type,
                depth=depth,
                parent_url=parent_url,
            ):
                added += 1

        return added

    def get_next(self) -> Optional[CrawlURL]:
        """
        Get the next URL to crawl (highest priority pending).

        Returns:
            Next CrawlURL or None if empty
        """
        while self._pending_order:
            url = self._pending_order[0]
            crawl_url = self._urls.get(url)

            if crawl_url and crawl_url.status == URLStatus.PENDING:
                crawl_url.status = URLStatus.IN_PROGRESS
                self._pending_order.pop(0)
                self._maybe_save()
                return crawl_url

            # Remove stale entry
            self._pending_order.pop(0)

        return None

    def mark_completed(
        self,
        url: str,
        discovered_urls: Optional[list[tuple[str, int]]] = None,
    ) -> None:
        """
        Mark a URL as completed.

        Args:
            url: URL that was crawled
            discovered_urls: New URLs discovered (url, priority)
        """
        if url not in self._urls:
            return

        crawl_url = self._urls[url]
        crawl_url.status = URLStatus.COMPLETED
        crawl_url.crawled_at = datetime.now(timezone.utc)
        self._maybe_save()

        # Add discovered URLs
        if discovered_urls:
            self.add_urls(
                discovered_urls,
                depth=crawl_url.depth + 1,
                parent_url=url,
            )

    def mark_failed(self, url: str, error: str, retry: bool = True) -> None:
        """
        Mark a URL as failed.

        Args:
            url: URL that failed
            error: Error message
            retry: Whether to retry later
        """
        if url not in self._urls:
            return

        crawl_url = self._urls[url]
        crawl_url.error = error
        crawl_url.retry_count += 1

        if retry and crawl_url.retry_count < 3:
            # Re-add with lower priority
            crawl_url.status = URLStatus.PENDING
            crawl_url.priority += 100  # Lower priority for retries
            self._insert_pending(url, crawl_url.priority)
        else:
            crawl_url.status = URLStatus.FAILED

        self._maybe_save()

    def mark_skipped(self, url: str, reason: str = "") -> None:
        """Mark a URL as skipped."""
        if url in self._urls:
            self._urls[url].status = URLStatus.SKIPPED
            if reason:
                self._urls[url].error = reason
            self._maybe_save()

    def get_stats(self) -> dict[str, Any]:
        """Get crawl list statistics."""
        stats = {
            "total": len(self._urls),
            "pending": 0,
            "in_progress": 0,
            "completed": 0,
            "failed": 0,
            "skipped": 0,
            "by_type": {},
            "by_priority": {},
        }

        for crawl_url in self._urls.values():
            # By status
            status_key = crawl_url.status.value
            stats[status_key] = stats.get(status_key, 0) + 1

            # By page type
            page_type = crawl_url.page_type or "unknown"
            stats["by_type"][page_type] = stats["by_type"].get(page_type, 0) + 1

            # By priority bucket
            if crawl_url.status == URLStatus.PENDING:
                bucket = f"p{crawl_url.priority // 10 * 10}"
                stats["by_priority"][bucket] = stats["by_priority"].get(bucket, 0) + 1

        return stats

    def iter_pending(self) -> Iterator[CrawlURL]:
        """Iterate over pending URLs in priority order."""
        for url in self._pending_order:
            if url in self._urls and self._urls[url].status == URLStatus.PENDING:
                yield self._urls[url]

    def iter_by_status(self, status: URLStatus) -> Iterator[CrawlURL]:
        """Iterate over URLs with given status."""
        for crawl_url in self._urls.values():
            if crawl_url.status == status:
                yield crawl_url

    def contains(self, url: str) -> bool:
        """Check if URL is in the list."""
        return url in self._urls

    def get_url(self, url: str) -> Optional[CrawlURL]:
        """Get a specific URL entry."""
        return self._urls.get(url)

    def update_priorities(self, updates: dict[str, int]) -> int:
        """
        Batch update priorities.

        Args:
            updates: dict of url -> new_priority

        Returns:
            Number of URLs updated
        """
        count = 0
        for url, priority in updates.items():
            if url in self._urls:
                self._urls[url].priority = priority
                count += 1

        if count > 0:
            self._rebuild_pending_order()
            self._maybe_save()

        return count

    def _rebuild_pending_order(self) -> None:
        """Rebuild the sorted pending order."""
        pending = [
            (url, crawl_url.priority, crawl_url.discovered_at)
            for url, crawl_url in self._urls.items()
            if crawl_url.status == URLStatus.PENDING
        ]
        # Sort by priority (asc), then by discovered_at (asc)
        pending.sort(key=lambda x: (x[1], x[2]))
        self._pending_order = [url for url, _, _ in pending]

    def _insert_pending(self, url: str, priority: int) -> None:
        """Insert URL in sorted position."""
        crawl_url = self._urls[url]

        # Binary search for insertion point
        left, right = 0, len(self._pending_order)
        while left < right:
            mid = (left + right) // 2
            mid_url = self._pending_order[mid]
            mid_entry = self._urls.get(mid_url)
            if mid_entry and (mid_entry.priority, mid_entry.discovered_at) < (
                priority,
                crawl_url.discovered_at,
            ):
                left = mid + 1
            else:
                right = mid

        self._pending_order.insert(left, url)

    def _maybe_save(self) -> None:
        """Save if auto_save is enabled and interval reached."""
        self._modifications += 1
        if self.auto_save and self._modifications >= self.save_interval:
            self.save()

    def __len__(self) -> int:
        """Return total number of URLs."""
        return len(self._urls)

    def __contains__(self, url: str) -> bool:
        """Check if URL is in list."""
        return url in self._urls
