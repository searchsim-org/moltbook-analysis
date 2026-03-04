"""
URL discovery scanner CLI for creating prioritized crawl lists.

Scans moltbook.com to discover and prioritize URLs for crawling.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

import typer
from rich.console import Console
from rich.progress import Progress, SpinnerColumn, TextColumn, BarColumn, TaskProgressColumn
from rich.table import Table

from moltbook_analysis.browser.manager import BrowserManager, BrowserConfig
from moltbook_analysis.browser.proxy import ProxyRotator
from moltbook_analysis.crawler.crawl_list import CrawlListManager, URLPriority, URLStatus
from moltbook_analysis.utils.logging import get_logger

logger = get_logger(__name__)
console = Console()

app = typer.Typer(help="Discover and prioritize URLs for crawling")


# URL patterns for moltbook.com
URL_PATTERNS = {
    "community_index": re.compile(r"^/m/?$"),
    "community": re.compile(r"^/m/([^/]+)/?$"),
    "community_sort": re.compile(r"^/m/([^/]+)/(hot|new|top|rising)/?$"),
    "post": re.compile(r"^/m/([^/]+)/comments/([^/]+)"),
    "post_direct": re.compile(r"^/post/([^/]+)"),  # Direct post links
    "comment": re.compile(r"^/m/([^/]+)/comments/([^/]+)/comment/([^/]+)"),
    "user": re.compile(r"^/u/([^/]+)/?$"),
    "user_section": re.compile(r"^/u/([^/]+)/(posts|comments|saved)/?$"),
}


def classify_url(url: str) -> tuple[Optional[str], int]:
    """
    Classify a URL and assign priority.

    Returns:
        (page_type, priority)
    """
    try:
        parsed = urlparse(url)
        path = parsed.path

        # Check patterns in order of specificity
        # Priority order: communities > posts > comments > users
        if URL_PATTERNS["comment"].match(path):
            return "comment", URLPriority.MEDIUM.value  # Comments have content

        if URL_PATTERNS["post"].match(path):
            return "post", URLPriority.HIGH.value  # Posts are high priority

        if URL_PATTERNS["post_direct"].match(path):
            return "post", URLPriority.HIGH.value  # Posts are high priority

        if URL_PATTERNS["community_sort"].match(path):
            return "community_sort", URLPriority.HIGH.value

        if URL_PATTERNS["community"].match(path):
            return "community", URLPriority.HIGH.value

        if URL_PATTERNS["community_index"].match(path):
            return "community_index", URLPriority.CRITICAL.value

        if URL_PATTERNS["user_section"].match(path):
            return "user_section", URLPriority.LOWEST.value  # User sections lowest

        if URL_PATTERNS["user"].match(path):
            return "user", URLPriority.LOW.value  # Profiles lower priority

        # Other moltbook pages
        if parsed.netloc in ("moltbook.com", "www.moltbook.com"):
            return "other", URLPriority.LOWEST.value

        return None, URLPriority.LOWEST.value

    except Exception:
        return None, URLPriority.LOWEST.value


def is_moltbook_url(url: str) -> bool:
    """Check if URL is a moltbook.com URL."""
    try:
        parsed = urlparse(url)
        return parsed.netloc.lower() in ("moltbook.com", "www.moltbook.com")
    except Exception:
        return False


def normalize_url(url: str) -> str:
    """Normalize URL for deduplication."""
    try:
        parsed = urlparse(url)
        # Remove trailing slashes, fragments, and some query params
        path = parsed.path.rstrip("/") or "/"
        # Keep essential query params only
        return f"https://{parsed.netloc}{path}"
    except Exception:
        return url


# Pagination patterns for moltbook.com (handles 13K+ communities)
PAGINATION_PATTERNS = [
    re.compile(r'href=["\']([^"\']*[?&]page=\d+[^"\']*)["\']'),
    re.compile(r'href=["\']([^"\']*[?&]after=[^"\']+)["\']'),
    re.compile(r'href=["\']([^"\']*[?&]cursor=[^"\']+)["\']'),
    re.compile(r'href=["\'](/m/[^"\']*\?sort=\w+(?:&page=\d+)?)["\']'),
]


async def _discover_pagination(
    html: str,
    current_url: str,
    current_depth: int,
    crawl_list: CrawlListManager,
) -> int:
    """
    Discover pagination links from HTML for large-scale crawling.

    Handles common pagination patterns:
    - ?page=N
    - ?after=cursor
    - ?cursor=token
    - Sort views with pagination

    Returns:
        Number of pagination URLs added
    """
    added = 0
    base_parsed = urlparse(current_url)
    base_url = f"https://{base_parsed.netloc}"

    for pattern in PAGINATION_PATTERNS:
        matches = pattern.findall(html)
        for match in matches:
            # Build full URL
            if match.startswith("http"):
                full_url = match
            elif match.startswith("/"):
                full_url = base_url + match
            else:
                continue

            if not is_moltbook_url(full_url):
                continue

            normalized = normalize_url(full_url)
            if normalized in crawl_list:
                continue

            page_type, priority = classify_url(normalized)
            if page_type is None:
                continue

            # Pagination URLs get same depth as parent (they're not deeper)
            if crawl_list.add_url(
                url=normalized,
                priority=priority,
                page_type=page_type,
                depth=current_depth,  # Same depth for pagination
                parent_url=current_url,
            ):
                added += 1

    return added


@app.command("scan")
def scan_site(
    output: Path = typer.Option(
        Path("./crawl_list.jsonl"),
        "--output", "-o",
        help="Output file for crawl list",
    ),
    seeds: list[str] = typer.Option(
        ["https://moltbook.com/m"],
        "--seed", "-s",
        help="Seed URLs to start discovery",
    ),
    seed_file: Optional[Path] = typer.Option(
        None,
        "--seed-file",
        help="File with seed URLs (one per line)",
    ),
    max_pages: int = typer.Option(
        100,
        "--max-pages", "-n",
        help="Maximum pages to scan during discovery",
    ),
    depth: int = typer.Option(
        3,
        "--depth", "-d",
        help="Maximum depth to explore",
    ),
    headless: bool = typer.Option(
        True,
        "--headless/--no-headless",
        help="Run browser in headless mode",
    ),
    stealth: bool = typer.Option(
        True,
        "--stealth/--no-stealth",
        help="Use Camoufox for stealth browsing (anti-detection)",
    ),
    wait_selector: Optional[str] = typer.Option(
        None,
        "--wait-for", "-w",
        help="CSS selector to wait for on each page",
    ),
    proxy: list[str] = typer.Option(
        [],
        "--proxy", "-p",
        help="Proxy URLs (can specify multiple)",
    ),
    proxy_file: Optional[Path] = typer.Option(
        None,
        "--proxy-file",
        help="File with proxy URLs (one per line)",
    ),
    proxy_strategy: str = typer.Option(
        "round_robin",
        "--proxy-strategy",
        help="Proxy rotation strategy: round_robin, random, least_used",
    ),
    delay: float = typer.Option(
        1.0,
        "--delay",
        help="Delay between requests in seconds",
    ),
    follow_pagination: bool = typer.Option(
        True,
        "--follow-pagination/--no-pagination",
        help="Follow pagination links to discover more content",
    ),
) -> None:
    """
    Scan moltbook.com to discover and prioritize URLs.

    Creates a crawl list ordered by relevance (communities first,
    then popular posts, then comments).

    For large-scale discovery (13K+ communities), use:
      --max-pages 500 --depth 4 --follow-pagination
    """
    console.print("[bold blue]Starting URL discovery scan...[/]")

    # Load seeds from file if provided
    all_seeds = list(seeds)
    if seed_file and seed_file.exists():
        with open(seed_file) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    all_seeds.append(line)
        console.print(f"[dim]Loaded {len(all_seeds)} seed URLs[/]")

    # Setup proxy rotator if proxies provided
    proxy_rotator = None
    if proxy or proxy_file:
        proxy_rotator = ProxyRotator(
            proxies=list(proxy) if proxy else None,
            proxy_file=proxy_file,
            rotation_strategy=proxy_strategy,
        )
        console.print(f"[dim]Proxy rotation enabled: {len(proxy_rotator)} proxies[/]")

    asyncio.run(_scan_async(
        output=output,
        seeds=all_seeds,
        max_pages=max_pages,
        depth=depth,
        headless=headless,
        stealth=stealth,
        wait_selector=wait_selector,
        proxy_rotator=proxy_rotator,
        delay=delay,
        follow_pagination=follow_pagination,
    ))


async def _scan_async(
    output: Path,
    seeds: list[str],
    max_pages: int,
    depth: int,
    headless: bool,
    stealth: bool,
    wait_selector: Optional[str],
    proxy_rotator: Optional[ProxyRotator],
    delay: float,
    follow_pagination: bool,
) -> None:
    """Async scan implementation."""
    # Initialize crawl list
    crawl_list = CrawlListManager(output, auto_save=True, save_interval=10)
    crawl_list.load()

    # Add seeds
    for seed in seeds:
        page_type, priority = classify_url(seed)
        crawl_list.add_url(
            url=seed,
            priority=priority,
            page_type=page_type,
            depth=0,
        )

    # Initialize browser with proxy support
    browser_config = BrowserConfig(
        headless=headless,
        use_stealth=stealth,
        block_images=True,
        block_media=True,
    )
    browser = BrowserManager(browser_config, proxy_rotator=proxy_rotator)

    pages_scanned = 0
    urls_discovered = 0

    try:
        await browser.start()

        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            TaskProgressColumn(),
            console=console,
        ) as progress:
            task = progress.add_task("[cyan]Scanning...", total=max_pages)

            while pages_scanned < max_pages:
                # Get next URL to scan
                crawl_url = crawl_list.get_next()
                if crawl_url is None:
                    console.print("[yellow]No more URLs to scan[/]")
                    break

                # Check depth limit
                if crawl_url.depth > depth:
                    crawl_list.mark_skipped(crawl_url.url, "depth limit")
                    continue

                progress.update(
                    task,
                    description=f"[cyan]Scanning {crawl_url.url[:60]}...",
                )

                # Fetch page
                try:
                    result = await browser.fetch_page(
                        url=crawl_url.url,
                        wait_for=wait_selector,
                        extract_links=True,
                    )

                    if result.error:
                        crawl_list.mark_failed(crawl_url.url, result.error)
                        continue

                    # Process discovered links
                    added = 0
                    for link in result.links:
                        if not is_moltbook_url(link):
                            continue

                        normalized = normalize_url(link)
                        if normalized in crawl_list:
                            continue

                        page_type, priority = classify_url(normalized)
                        if page_type is None:
                            continue

                        # Add URL with proper page_type
                        if crawl_list.add_url(
                            url=normalized,
                            priority=priority,
                            page_type=page_type,
                            depth=crawl_url.depth + 1,
                            parent_url=crawl_url.url,
                        ):
                            added += 1

                    # Handle pagination for scale (13K+ communities)
                    if follow_pagination:
                        pagination_added = await _discover_pagination(
                            result.html,
                            crawl_url.url,
                            crawl_url.depth,
                            crawl_list,
                        )
                        added += pagination_added

                    urls_discovered += added

                    # Mark completed
                    crawl_list.mark_completed(crawl_url.url)
                    pages_scanned += 1

                    progress.update(task, advance=1)

                    # Show periodic stats
                    if pages_scanned % 25 == 0:
                        stats = crawl_list.get_stats()
                        console.print(
                            f"[dim]Progress: {pages_scanned} scanned, "
                            f"{stats['pending']} pending, {urls_discovered} discovered[/]"
                        )

                    # Delay between requests
                    await asyncio.sleep(delay)

                except Exception as e:
                    logger.warning("Scan error", url=crawl_url.url, error=str(e))
                    crawl_list.mark_failed(crawl_url.url, str(e))

    finally:
        await browser.stop()
        crawl_list.save(force=True)

    # Print summary
    stats = crawl_list.get_stats()

    console.print()
    console.print("[bold green]Discovery scan complete![/]")
    console.print()

    table = Table(title="Crawl List Summary")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", style="green")

    table.add_row("Pages Scanned", str(pages_scanned))
    table.add_row("URLs Discovered", str(urls_discovered))
    table.add_row("Total URLs", str(stats["total"]))
    table.add_row("Pending", str(stats["pending"]))
    table.add_row("Completed", str(stats["completed"]))
    table.add_row("Failed", str(stats["failed"]))

    console.print(table)

    # Type breakdown
    if stats["by_type"]:
        console.print()
        type_table = Table(title="URLs by Type")
        type_table.add_column("Type", style="cyan")
        type_table.add_column("Count", style="green")

        for page_type, count in sorted(
            stats["by_type"].items(), key=lambda x: -x[1]
        ):
            type_table.add_row(page_type, str(count))

        console.print(type_table)

    console.print()
    console.print(f"Crawl list saved to: [bold]{output}[/]")


@app.command("show")
def show_list(
    list_path: Path = typer.Argument(
        ...,
        help="Path to crawl list file",
    ),
    status: Optional[str] = typer.Option(
        None,
        "--status", "-s",
        help="Filter by status (pending, completed, failed)",
    ),
    page_type: Optional[str] = typer.Option(
        None,
        "--type", "-t",
        help="Filter by page type",
    ),
    limit: int = typer.Option(
        20,
        "--limit", "-n",
        help="Maximum URLs to show",
    ),
) -> None:
    """Show contents of a crawl list."""
    crawl_list = CrawlListManager(list_path)
    loaded = crawl_list.load()

    if loaded == 0:
        console.print("[yellow]No URLs in crawl list[/]")
        return

    # Filter and display
    shown = 0
    table = Table(title=f"Crawl List: {list_path.name}")
    table.add_column("Priority", style="cyan", width=8)
    table.add_column("Status", style="yellow", width=12)
    table.add_column("Type", style="magenta", width=15)
    table.add_column("URL", style="green")

    filter_status = URLStatus(status) if status else None

    for crawl_url in crawl_list.iter_pending():
        if shown >= limit:
            break
        if filter_status and crawl_url.status != filter_status:
            continue
        if page_type and crawl_url.page_type != page_type:
            continue

        table.add_row(
            str(crawl_url.priority),
            crawl_url.status.value,
            crawl_url.page_type or "?",
            crawl_url.url[:80],
        )
        shown += 1

    console.print(table)

    stats = crawl_list.get_stats()
    console.print(f"\n[dim]Showing {shown} of {stats['total']} URLs ({stats['pending']} pending)[/]")


@app.command("stats")
def show_stats(
    list_path: Path = typer.Argument(
        ...,
        help="Path to crawl list file",
    ),
) -> None:
    """Show statistics for a crawl list."""
    crawl_list = CrawlListManager(list_path)
    crawl_list.load()

    stats = crawl_list.get_stats()

    # Status table
    table = Table(title="Crawl List Statistics")
    table.add_column("Status", style="cyan")
    table.add_column("Count", style="green")
    table.add_column("Percent", style="yellow")

    total = stats["total"] or 1
    for status in ["pending", "in_progress", "completed", "failed", "skipped"]:
        count = stats.get(status, 0)
        pct = count / total * 100
        table.add_row(status, str(count), f"{pct:.1f}%")

    console.print(table)

    # Type breakdown
    if stats["by_type"]:
        console.print()
        type_table = Table(title="By Page Type")
        type_table.add_column("Type", style="cyan")
        type_table.add_column("Count", style="green")

        for ptype, count in sorted(stats["by_type"].items(), key=lambda x: -x[1]):
            type_table.add_row(ptype, str(count))

        console.print(type_table)

    # Priority breakdown (pending only)
    if stats["by_priority"]:
        console.print()
        pri_table = Table(title="Pending by Priority")
        pri_table.add_column("Priority", style="cyan")
        pri_table.add_column("Count", style="green")

        for pri, count in sorted(stats["by_priority"].items()):
            pri_table.add_row(pri, str(count))

        console.print(pri_table)


@app.command("add")
def add_urls(
    list_path: Path = typer.Argument(
        ...,
        help="Path to crawl list file",
    ),
    urls: list[str] = typer.Option(
        [],
        "--url", "-u",
        help="URLs to add",
    ),
    urls_file: Optional[Path] = typer.Option(
        None,
        "--file", "-f",
        help="File with URLs (one per line)",
    ),
    priority: int = typer.Option(
        URLPriority.MEDIUM.value,
        "--priority", "-p",
        help="Priority for added URLs",
    ),
) -> None:
    """Add URLs to a crawl list."""
    crawl_list = CrawlListManager(list_path)
    crawl_list.load()

    all_urls = list(urls)

    # Load from file
    if urls_file and urls_file.exists():
        with open(urls_file) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    all_urls.append(line)

    added = 0
    for url in all_urls:
        page_type, auto_priority = classify_url(url)
        # Use provided priority or auto-detected
        final_priority = priority if priority != URLPriority.MEDIUM.value else auto_priority

        if crawl_list.add_url(url=url, priority=final_priority, page_type=page_type):
            added += 1

    crawl_list.save(force=True)

    console.print(f"[green]Added {added} URLs to crawl list[/]")
    console.print(f"[dim]Total: {len(crawl_list)} URLs[/]")


@app.command("reset")
def reset_status(
    list_path: Path = typer.Argument(
        ...,
        help="Path to crawl list file",
    ),
    status: str = typer.Option(
        "failed",
        "--status", "-s",
        help="Reset URLs with this status to pending",
    ),
) -> None:
    """Reset failed/skipped URLs to pending for retry."""
    crawl_list = CrawlListManager(list_path)
    crawl_list.load()

    reset_status_enum = URLStatus(status)
    count = 0

    for crawl_url in list(crawl_list.iter_by_status(reset_status_enum)):
        crawl_url.status = URLStatus.PENDING
        crawl_url.retry_count = 0
        crawl_url.error = None
        count += 1

    if count > 0:
        crawl_list._rebuild_pending_order()
        crawl_list.save(force=True)

    console.print(f"[green]Reset {count} URLs from {status} to pending[/]")


@app.command("seeds")
def generate_seeds(
    output: Path = typer.Option(
        Path("./seeds.txt"),
        "--output", "-o",
        help="Output file for seed URLs",
    ),
    include_sorts: bool = typer.Option(
        True,
        "--include-sorts/--no-sorts",
        help="Include sort variations (hot, new, top, rising)",
    ),
) -> None:
    """
    Generate comprehensive seed URLs for full moltbook discovery.

    Creates seed URLs targeting all entry points:
    - Main community index
    - Sort variations (hot, new, top, rising)
    - User directory (if available)

    This helps discover 13K+ communities efficiently.
    """
    seeds = []

    # Main community index (highest priority)
    seeds.append("https://moltbook.com/m")

    # Sort variations for community discovery
    if include_sorts:
        for sort in ["hot", "new", "top", "rising"]:
            seeds.append(f"https://moltbook.com/m?sort={sort}")

    # Write seeds to file
    with open(output, "w") as f:
        for seed in seeds:
            f.write(seed + "\n")

    console.print(f"[green]Generated {len(seeds)} seed URLs[/]")
    console.print(f"[dim]Saved to: {output}[/]")
    console.print()
    console.print("[bold]Usage:[/]")
    console.print(f"  moltbook_analysis discover scan --seed-file {output} --max-pages 500")


# Average sizes per page type (in KB) - based on typical moltbook.com pages
PAGE_SIZE_ESTIMATES = {
    "community_index": 150,  # Main listing page
    "community": 120,        # Individual community page
    "community_sort": 120,   # Community with sort
    "post": 80,              # Post with comments
    "comment": 40,           # Individual comment thread
    "user": 60,              # User profile
    "user_section": 50,      # User posts/comments section
    "other": 50,             # Other pages
}

# Compression ratios for storage
COMPRESSION_RATIOS = {
    "raw_zstd": 0.25,        # Raw HTML with zstd compression
    "parquet": 0.15,         # Parquet with zstd (structured data only)
    "metadata_jsonl": 0.02,  # JSONL metadata (small)
}


def _estimate_storage(stats: dict) -> dict:
    """
    Estimate storage requirements based on URL types.

    Returns dict with size estimates in bytes.
    """
    by_type = stats.get("by_type", {})
    pending = stats.get("pending", 0)

    # Calculate raw HTML size
    raw_size_kb = 0
    for page_type, count in by_type.items():
        avg_size = PAGE_SIZE_ESTIMATES.get(page_type, PAGE_SIZE_ESTIMATES["other"])
        raw_size_kb += count * avg_size

    # If no type breakdown, use average
    if raw_size_kb == 0:
        raw_size_kb = pending * 80  # Average page size

    raw_bytes = raw_size_kb * 1024

    return {
        "raw_uncompressed": raw_bytes,
        "raw_compressed": int(raw_bytes * COMPRESSION_RATIOS["raw_zstd"]),
        "parquet": int(raw_bytes * COMPRESSION_RATIOS["parquet"]),
        "metadata": int(pending * 500),  # ~500 bytes per URL metadata
        "total_min": int(raw_bytes * COMPRESSION_RATIOS["parquet"] + pending * 500),
        "total_max": int(raw_bytes * COMPRESSION_RATIOS["raw_zstd"] + raw_bytes * COMPRESSION_RATIOS["parquet"] + pending * 500),
    }


def _format_size(bytes_size: int) -> str:
    """Format bytes as human-readable size."""
    if bytes_size >= 1024 ** 3:
        return f"{bytes_size / (1024 ** 3):.1f} GB"
    elif bytes_size >= 1024 ** 2:
        return f"{bytes_size / (1024 ** 2):.1f} MB"
    elif bytes_size >= 1024:
        return f"{bytes_size / 1024:.1f} KB"
    return f"{bytes_size} bytes"


@app.command("estimate")
def estimate_crawl(
    list_path: Path = typer.Argument(
        ...,
        help="Path to crawl list file",
    ),
    requests_per_second: float = typer.Option(
        1.0,
        "--rps",
        help="Requests per second",
    ),
) -> None:
    """
    Estimate crawl time and resources for a crawl list.

    Helps plan large-scale crawls of 13K+ communities.
    Shows estimated time, storage requirements, and recommendations.
    """
    crawl_list = CrawlListManager(list_path)
    crawl_list.load()

    stats = crawl_list.get_stats()
    pending = stats["pending"]
    total = stats["total"]

    # Calculate time estimates
    total_seconds = pending / requests_per_second
    hours = total_seconds / 3600
    days = hours / 24

    # Calculate storage estimates
    storage = _estimate_storage(stats)

    console.print()

    # Time estimate table
    table = Table(title="Crawl Time Estimate")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", style="green")

    table.add_row("Total URLs", str(total))
    table.add_row("Pending URLs", str(pending))
    table.add_row("Already crawled", str(stats.get("completed", 0)))
    table.add_row("Request rate", f"{requests_per_second}/sec")
    table.add_row("Estimated time", f"{hours:.1f} hours ({days:.1f} days)")

    console.print(table)

    # Storage estimate table
    console.print()
    storage_table = Table(title="Storage Estimate")
    storage_table.add_column("Storage Type", style="cyan")
    storage_table.add_column("Size", style="green")
    storage_table.add_column("Notes", style="dim")

    storage_table.add_row(
        "Raw HTML (compressed)",
        _format_size(storage["raw_compressed"]),
        "zstd compression (~75% reduction)"
    )
    storage_table.add_row(
        "Parquet (structured)",
        _format_size(storage["parquet"]),
        "Extracted content only"
    )
    storage_table.add_row(
        "Metadata (JSONL)",
        _format_size(storage["metadata"]),
        "URLs, timestamps, status"
    )
    storage_table.add_row("", "", "")
    storage_table.add_row(
        "[bold]Total (min)[/]",
        f"[bold]{_format_size(storage['total_min'])}[/]",
        "Parquet + metadata only"
    )
    storage_table.add_row(
        "[bold]Total (max)[/]",
        f"[bold]{_format_size(storage['total_max'])}[/]",
        "Raw + Parquet + metadata"
    )

    console.print(storage_table)

    # Type breakdown
    if stats["by_type"]:
        console.print()
        type_table = Table(title="URLs by Type")
        type_table.add_column("Type", style="cyan")
        type_table.add_column("Count", style="green")
        type_table.add_column("Est. Size", style="yellow")

        for ptype, count in sorted(stats["by_type"].items(), key=lambda x: -x[1]):
            avg_size = PAGE_SIZE_ESTIMATES.get(ptype, PAGE_SIZE_ESTIMATES["other"])
            type_size = count * avg_size * 1024 * COMPRESSION_RATIOS["raw_zstd"]
            type_table.add_row(ptype, str(count), _format_size(int(type_size)))

        console.print(type_table)

    # Recommendations
    console.print()
    if pending > 10000:
        console.print("[yellow]Recommendations for large crawl:[/]")
        console.print("  - Use multiple proxies: --proxy-file proxies.txt")
        console.print("  - Consider --no-stealth for better proxy support")
        console.print("  - Run in background with logging to file")
        console.print("  - Increase parallelism if bandwidth allows")

    if storage["total_max"] > 10 * 1024 ** 3:  # > 10 GB
        console.print()
        console.print("[yellow]Storage recommendations:[/]")
        console.print(f"  - Ensure at least {_format_size(int(storage['total_max'] * 1.2))} free disk space")
        console.print("  - Consider storing raw HTML on separate volume")
        console.print("  - Use --parquet-only mode to skip raw storage (if available)")


if __name__ == "__main__":
    app()
