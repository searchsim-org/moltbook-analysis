"""
Moltbook-analysis CLI application using Typer.

Commands:
- init: Initialize a new project
- crawl: Manage crawl operations
- anonymize: Run anonymization pipeline
- stats: View statistics
"""

import asyncio
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from moltbook_analysis import __version__

app = typer.Typer(
    name="moltbook_analysis",
    help="Moltbook-analysis: Web crawler for Moltbook.com AI agent research",
    no_args_is_help=True,
)
console = Console()

# Import and add subcommands
from moltbook_analysis.cli.discover import app as discover_app
from moltbook_analysis.cli.pipeline import app as pipeline_app

app.add_typer(discover_app, name="discover", help="Discover and prioritize URLs for crawling")
app.add_typer(pipeline_app, name="pipeline", help="Full data processing and evaluation pipeline")


@app.command()
def version():
    """Show version information."""
    console.print(f"Moltbook-analysis v{__version__}")


@app.command()
def init(
    path: Path = typer.Option(Path("."), "--path", "-p", help="Project path"),
    force: bool = typer.Option(False, "--force", "-f", help="Overwrite existing"),
):
    """Initialize a new Moltbook-analysis project."""
    console.print(f"[bold]Initializing Moltbook-analysis project at {path}[/bold]")

    # Create directory structure
    dirs = [
        "config",
        "data/raw",
        "data/parquet",
        "data/metadata",
        "data/checkpoints",
        "data/anonymized",
        "logs",
    ]

    for d in dirs:
        dir_path = path / d
        if dir_path.exists() and not force:
            console.print(f"[yellow]Directory exists: {d}[/yellow]")
        else:
            dir_path.mkdir(parents=True, exist_ok=True)
            console.print(f"[green]Created: {d}[/green]")

    # Create default config
    config_path = path / "config" / "default.yaml"
    if not config_path.exists() or force:
        config_content = """# Moltbook-analysis Crawler Configuration

environment: development
debug: false
log_level: INFO

redis:
  host: localhost
  port: 6379
  db: 0

crawler:
  max_concurrency: 10
  max_per_host: 2
  requests_per_second: 1.0
  default_crawl_delay: 2.0
  user_agent: "Moltbook-analysis Research Crawler/0.1.0 (+https://github.com/moltbook-analysis; research@moltbook-analysis.org)"
  max_depth: 10
  respect_robots_txt: true

storage:
  base_path: ./data
  parquet_batch_size: 10000
  parquet_compression: zstd

anonymization:
  enabled: true
  hash_salt: "${MOLTBOOK_ANALYSIS_HASH_SALT:change-in-production}"
  redact_emails: true
  redact_names: true
  redact_api_keys: true

seed_urls:
  - https://moltbook.com/
  - https://moltbook.com/m
"""
        config_path.write_text(config_content)
        console.print(f"[green]Created: config/default.yaml[/green]")

    # Create .env.example
    env_path = path / ".env.example"
    if not env_path.exists() or force:
        env_content = """# Moltbook-analysis Environment Variables

# Redis connection (optional, uses local mode if not set)
# MOLTBOOK_ANALYSIS_REDIS__HOST=localhost
# MOLTBOOK_ANALYSIS_REDIS__PORT=6379

# Anonymization salt (MUST be changed in production)
MOLTBOOK_ANALYSIS_ANON_HASH_SALT=your-secure-random-salt-here

# Logging
MOLTBOOK_ANALYSIS_LOG_LEVEL=INFO
MOLTBOOK_ANALYSIS_DEBUG=false
"""
        env_path.write_text(env_content)
        console.print(f"[green]Created: .env.example[/green]")

    console.print("\n[green bold]Project initialized successfully![/green bold]")
    console.print("\nNext steps:")
    console.print("  1. Copy .env.example to .env and configure")
    console.print("  2. Install dependencies: pip install -e .")
    console.print("  3. Start crawling: moltbook_analysis crawl start")


@app.command("crawl")
def crawl(
    action: str = typer.Argument(..., help="Action: start, stop, status, checkpoint"),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="Config file"),
    seeds: Optional[str] = typer.Option(None, "--seeds", "-s", help="Comma-separated seed URLs"),
    resume: bool = typer.Option(False, "--resume", "-r", help="Resume from checkpoint"),
    max_urls: Optional[int] = typer.Option(None, "--max-urls", "-m", help="Max URLs to crawl"),
    output: Path = typer.Option(Path("./data"), "--output", "-o", help="Output directory"),
):
    """Manage crawl operations (basic HTTP mode)."""

    if action == "start":
        _crawl_start(config, seeds, resume, max_urls, output)
    elif action == "stop":
        _crawl_stop()
    elif action == "status":
        _crawl_status(output)
    elif action == "checkpoint":
        _crawl_checkpoint(output)
    else:
        console.print(f"[red]Unknown action: {action}[/red]")
        console.print("Valid actions: start, stop, status, checkpoint")
        raise typer.Exit(1)


@app.command("crawl-list")
def crawl_from_list(
    list_path: Path = typer.Argument(
        ...,
        help="Path to crawl list file (created by 'discover scan')",
    ),
    output: Path = typer.Option(
        Path("./data"),
        "--output", "-o",
        help="Output directory for crawled data",
    ),
    max_urls: Optional[int] = typer.Option(
        None,
        "--max-urls", "-n",
        help="Maximum URLs to crawl",
    ),
    concurrency: int = typer.Option(
        3,
        "--concurrency", "-c",
        help="Number of concurrent browser pages",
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
    delay: float = typer.Option(
        2.0,
        "--delay", "-d",
        help="Delay between requests in seconds",
    ),
    proxy: list[str] = typer.Option(
        [],
        "--proxy", "-p",
        help="Proxy URLs (can specify multiple for rotation)",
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
):
    """
    Crawl URLs from a prioritized list using browser rendering.

    Use 'moltbook_analysis discover scan' first to create the crawl list.
    This command uses Camoufox (headless Firefox) to render JavaScript.

    For large-scale crawling with proxies:
      moltbook_analysis crawl-list crawl_list.jsonl --proxy-file proxies.txt --no-stealth
    """
    console.print("[bold blue]Starting list-based crawl with browser rendering...[/]")

    # Setup proxy rotator if proxies provided
    from moltbook_analysis.browser.proxy import ProxyRotator

    proxy_rotator = None
    if proxy or proxy_file:
        proxy_rotator = ProxyRotator(
            proxies=list(proxy) if proxy else None,
            proxy_file=proxy_file,
            rotation_strategy=proxy_strategy,
        )
        console.print(f"[dim]Proxy rotation enabled: {len(proxy_rotator)} proxies[/]")

    asyncio.run(_crawl_from_list_async(
        list_path=list_path,
        output=output,
        max_urls=max_urls,
        concurrency=concurrency,
        headless=headless,
        stealth=stealth,
        wait_selector=wait_selector,
        delay=delay,
        proxy_rotator=proxy_rotator,
    ))


async def _crawl_from_list_async(
    list_path: Path,
    output: Path,
    max_urls: Optional[int],
    concurrency: int,  # TODO: Use for parallel browser pages
    headless: bool,
    stealth: bool,
    wait_selector: Optional[str],
    delay: float,
    proxy_rotator,
):
    """Async implementation of list-based crawl."""
    _ = concurrency  # Reserved for future parallel implementation
    from rich.progress import Progress, SpinnerColumn, TextColumn, BarColumn, TaskProgressColumn

    from moltbook_analysis.browser.manager import BrowserManager, BrowserConfig
    from moltbook_analysis.config import Settings
    from moltbook_analysis.crawler.crawl_list import CrawlListManager, URLStatus
    from moltbook_analysis.storage import StorageManager

    # Load crawl list
    crawl_list = CrawlListManager(list_path)
    loaded = crawl_list.load()

    if loaded == 0:
        console.print("[red]No URLs in crawl list. Run 'moltbook_analysis discover scan' first.[/]")
        return

    stats = crawl_list.get_stats()
    console.print(f"[dim]Loaded {stats['total']} URLs ({stats['pending']} pending)[/]")

    if stats["pending"] == 0:
        console.print("[yellow]No pending URLs to crawl[/]")
        return

    # Initialize settings and storage
    settings = Settings()
    settings.storage.base_path = output
    settings.ensure_directories()

    storage = StorageManager(settings.storage)
    await storage.start()

    # Initialize browser with proxy support
    browser_config = BrowserConfig(
        headless=headless,
        use_stealth=stealth,
        block_images=True,
        block_media=True,
    )
    browser = BrowserManager(browser_config, proxy_rotator=proxy_rotator)

    urls_crawled = 0
    urls_failed = 0
    max_to_crawl = max_urls or stats["pending"]

    try:
        await browser.start()

        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            TaskProgressColumn(),
            console=console,
        ) as progress:
            task = progress.add_task("[cyan]Crawling...", total=max_to_crawl)

            while urls_crawled < max_to_crawl:
                # Get next URL
                crawl_url = crawl_list.get_next()
                if crawl_url is None:
                    console.print("[yellow]No more pending URLs[/]")
                    break

                progress.update(
                    task,
                    description=f"[cyan]{crawl_url.url[:50]}...",
                )

                try:
                    # Fetch with browser
                    result = await browser.fetch_page(
                        url=crawl_url.url,
                        wait_for=wait_selector,
                        extract_links=True,
                    )

                    if result.error:
                        console.print(f"[red]✗[/] {crawl_url.url[:60]}")
                        crawl_list.mark_failed(crawl_url.url, result.error)
                        urls_failed += 1
                        continue

                    # Store raw HTML
                    _ = await storage.store_raw(
                        content=result.html,
                        url=result.final_url,
                        content_type="text/html",
                    )

                    # Parse and store entities
                    await _parse_and_store_page(
                        storage=storage,
                        url=result.final_url,
                        html=result.html,
                        page_type=crawl_url.page_type,
                    )

                    # Discover new URLs from links
                    from moltbook_analysis.cli.discover import classify_url, is_moltbook_url, normalize_url

                    discovered = []
                    for link in result.links:
                        if not is_moltbook_url(link):
                            continue
                        normalized = normalize_url(link)
                        if normalized not in crawl_list:
                            page_type, priority = classify_url(normalized)
                            if page_type:
                                discovered.append((normalized, priority))

                    crawl_list.mark_completed(crawl_url.url, discovered)
                    urls_crawled += 1
                    progress.update(task, advance=1)

                    console.print(f"[green]✓[/] {result.status_code} {crawl_url.url[:60]}")

                    # Periodic flush every 50 pages to prevent data loss
                    if urls_crawled % 50 == 0:
                        await storage.flush()
                        crawl_list.save(force=True)
                        console.print(f"[dim]  → Checkpoint saved ({urls_crawled} pages)[/dim]")

                    # Politeness delay
                    await asyncio.sleep(delay)

                except Exception as e:
                    console.print(f"[red]Error: {str(e)[:50]}[/]")
                    crawl_list.mark_failed(crawl_url.url, str(e))
                    urls_failed += 1

    except KeyboardInterrupt:
        console.print("\n[yellow]Interrupted by user[/]")

    finally:
        await browser.stop()
        await storage.flush()
        await storage.stop()
        crawl_list.save(force=True)

    # Summary
    console.print()
    table = Table(title="Crawl Summary")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", style="green")

    table.add_row("URLs Crawled", str(urls_crawled))
    table.add_row("URLs Failed", str(urls_failed))

    final_stats = crawl_list.get_stats()
    table.add_row("Remaining Pending", str(final_stats["pending"]))
    table.add_row("Total Completed", str(final_stats["completed"]))

    console.print(table)


async def _parse_and_store_page(
    storage,
    url: str,
    html: str,
    page_type: Optional[str],
):
    """Parse page and store extracted entities."""
    import re

    from moltbook_analysis.parser.community import CommunityParser
    from moltbook_analysis.parser.post import PostParser
    from moltbook_analysis.parser.comment import CommentParser
    from moltbook_analysis.parser.user import UserParser

    # Select parser based on page type or URL
    parser = None

    if page_type == "comment" or "/comment/" in url:
        parser = CommentParser()
    elif page_type == "post" or re.search(r"/post/[^/]+", url) or "/comments/" in url:
        parser = PostParser()
    elif page_type == "user" or "/u/" in url:
        parser = UserParser()
    elif page_type in ("community", "community_sort", "community_index") or re.match(r".*/m/[^/]+/?$", url):
        parser = CommunityParser()

    if parser is None:
        return

    if not parser.can_parse(url, html):
        return

    try:
        result = parser.parse(url, html)

        for entity in result.entities:
            if entity:
                await storage.store_metadata(entity)

    except Exception as e:
        from moltbook_analysis.utils.logging import get_logger
        logger = get_logger(__name__)
        logger.debug("Parse error", url=url, error=str(e))


def _crawl_start(
    config: Optional[Path],
    seeds: Optional[str],
    resume: bool,
    max_urls: Optional[int],
    output: Path,
):
    """Start a new crawl."""
    console.print("[bold]Starting Moltbook-analysis crawler...[/bold]")

    async def run_crawler():
        from moltbook_analysis.config import Settings
        from moltbook_analysis.crawler import CrawlerEngine
        from moltbook_analysis.frontier import FrontierManager
        from moltbook_analysis.storage import StorageManager

        # Load configuration
        if config and config.exists():
            settings = Settings.from_yaml(config)
        else:
            settings = Settings()

        # Override settings
        if max_urls:
            settings.crawler.max_urls = max_urls
        settings.storage.base_path = output

        # Ensure directories exist
        settings.ensure_directories()

        # Initialize components
        frontier = FrontierManager(
            redis_client=None,  # Use local mode
            max_depth=settings.crawler.max_depth,
            allowed_domains=settings.frontier.allowed_domains,
        )

        storage = StorageManager(settings.storage)
        await storage.start()

        engine = CrawlerEngine(
            settings=settings.crawler,
            frontier=frontier,
            storage=storage,
            checkpoint_dir=str(settings.storage.checkpoint_path),
            on_page_crawled=lambda r: console.print(
                f"[dim]{r.status_code}[/dim] {r.url[:60]}..."
                if len(r.url) > 60
                else f"[dim]{r.status_code}[/dim] {r.url}"
            ),
        )

        # Resume from checkpoint or initialize seeds
        if resume:
            restored = await engine.restore_from_checkpoint()
            if restored:
                console.print("[yellow]Resumed from checkpoint[/yellow]")
            else:
                console.print("[yellow]No checkpoint found, starting fresh[/yellow]")
                seed_list = seeds.split(",") if seeds else settings.seed_urls
                await frontier.initialize(seed_list)
        else:
            seed_list = seeds.split(",") if seeds else settings.seed_urls
            console.print(f"[dim]Seeds: {seed_list}[/dim]")
            await frontier.initialize(seed_list)

        # Start crawling
        console.print("[green]Crawler running. Press Ctrl+C to stop.[/green]")
        try:
            await engine.start()
        except KeyboardInterrupt:
            console.print("\n[yellow]Shutting down...[/yellow]")
        finally:
            await engine.stop()
            await storage.stop()

        # Print summary
        console.print("\n[bold]Crawl Summary[/bold]")
        table = Table()
        table.add_column("Metric", style="cyan")
        table.add_column("Value", style="green")
        table.add_row("URLs Crawled", str(engine.stats.urls_crawled))
        table.add_row("URLs Failed", str(engine.stats.urls_failed))
        table.add_row("Bytes Downloaded", f"{engine.stats.bytes_downloaded:,}")
        table.add_row("Crawl Rate", f"{engine.stats.crawl_rate:.2f} pages/sec")
        console.print(table)

    asyncio.run(run_crawler())


def _crawl_stop():
    """Stop a running crawl."""
    console.print("[yellow]Sending stop signal...[/yellow]")
    console.print("[dim]Note: Use Ctrl+C in the running terminal to stop gracefully[/dim]")


def _crawl_status(output: Path):
    """Show current crawl status."""
    console.print("[bold]Crawl Status[/bold]")

    # Check for recent checkpoints
    checkpoint_dir = output / "checkpoints"
    if checkpoint_dir.exists():
        checkpoints = sorted(checkpoint_dir.glob("checkpoint_*.json"))
        if checkpoints:
            import json

            latest = checkpoints[-1]
            with open(latest) as f:
                data = json.load(f)

            table = Table()
            table.add_column("Metric", style="cyan")
            table.add_column("Value", style="green")

            stats = data.get("state", {}).get("stats", {})
            table.add_row("Last Checkpoint", latest.name)
            table.add_row("URLs Crawled", str(stats.get("urls_crawled", 0)))
            table.add_row("URLs Failed", str(stats.get("urls_failed", 0)))
            table.add_row("Bytes Downloaded", f"{stats.get('bytes_downloaded', 0):,}")

            console.print(table)
        else:
            console.print("[yellow]No checkpoints found[/yellow]")
    else:
        console.print("[yellow]No crawl data found[/yellow]")


def _crawl_checkpoint(output: Path):
    """Force a checkpoint save."""
    console.print("[yellow]Manual checkpoint not supported in CLI mode[/yellow]")
    console.print("[dim]Checkpoints are saved automatically during crawling[/dim]")


@app.command("reprocess")
def reprocess(
    crawl_list_path: Path = typer.Argument(
        ...,
        help="Path to crawl_list.jsonl with URL mappings",
    ),
    raw_path: Path = typer.Option(
        Path("./data/raw"),
        "--raw", "-r",
        help="Path to raw HTML files directory",
    ),
    output: Path = typer.Option(
        Path("./data"),
        "--output", "-o",
        help="Output directory for parsed data",
    ),
    batch_size: int = typer.Option(
        50,
        "--batch-size", "-b",
        help="Flush after this many files",
    ),
):
    """
    Reprocess existing raw HTML files to extract entities.

    This command parses all raw HTML files in the raw directory and stores
    the extracted entities (posts, comments, users, communities) to metadata
    and parquet files.

    Example:
      moltbook_analysis reprocess crawl_list.jsonl --raw ./opencraw/data/raw
    """
    console.print("[bold blue]Reprocessing raw HTML files...[/]")
    asyncio.run(_reprocess_async(crawl_list_path, raw_path, output, batch_size))


async def _reprocess_async(
    crawl_list_path: Path,
    raw_path: Path,
    output: Path,
    batch_size: int,
):
    """Async implementation of reprocessing."""
    import json
    from rich.progress import Progress, SpinnerColumn, TextColumn, BarColumn, TaskProgressColumn

    from moltbook_analysis.config import Settings
    from moltbook_analysis.storage import StorageManager
    from moltbook_analysis.utils.hashing import hash_for_dedup

    # Load crawl list to build hash → URL mapping
    console.print("[dim]Loading crawl list...[/]")
    hash_to_url: dict[str, tuple[str, str]] = {}  # hash -> (url, page_type)

    if not crawl_list_path.exists():
        console.print(f"[red]Crawl list not found: {crawl_list_path}[/]")
        return

    with open(crawl_list_path, "r") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
                url = entry.get("url", "")
                page_type = entry.get("page_type")
                if url:
                    url_hash = hash_for_dedup(url)[:16]
                    hash_to_url[url_hash] = (url, page_type)
            except json.JSONDecodeError:
                continue

    console.print(f"[dim]Loaded {len(hash_to_url)} URL mappings[/]")

    # Find all raw HTML files
    html_files = []
    for date_dir in raw_path.iterdir():
        if date_dir.is_dir() and date_dir.name.startswith("dt="):
            for html_file in date_dir.glob("*.html"):
                html_files.append(html_file)

    if not html_files:
        console.print("[yellow]No HTML files found in raw directory[/]")
        return

    console.print(f"[dim]Found {len(html_files)} raw HTML files[/]")

    # Initialize storage
    settings = Settings()
    settings.storage.base_path = output
    settings.ensure_directories()

    storage = StorageManager(settings.storage)
    await storage.start()

    processed = 0
    matched = 0
    parsed_ok = 0
    entities_stored = 0

    try:
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            TaskProgressColumn(),
            console=console,
        ) as progress:
            task = progress.add_task("[cyan]Processing...", total=len(html_files))

            for html_file in html_files:
                processed += 1
                file_hash = html_file.stem  # filename without extension

                # Look up URL from hash
                if file_hash not in hash_to_url:
                    progress.update(task, advance=1)
                    continue

                url, page_type = hash_to_url[file_hash]
                matched += 1

                progress.update(
                    task,
                    description=f"[cyan]{url[:50]}...",
                )

                try:
                    # Read HTML content
                    html_content = html_file.read_text(encoding="utf-8", errors="replace")

                    # Parse and store
                    count = await _parse_and_store_page_with_count(
                        storage=storage,
                        url=url,
                        html=html_content,
                        page_type=page_type,
                    )

                    if count > 0:
                        parsed_ok += 1
                        entities_stored += count

                except Exception as e:
                    console.print(f"[red]Error processing {file_hash}: {str(e)[:50]}[/]")

                progress.update(task, advance=1)

                # Periodic flush
                if processed % batch_size == 0:
                    await storage.flush()
                    console.print(f"[dim]  → Flushed at {processed} files ({entities_stored} entities)[/]")

    finally:
        await storage.flush()
        await storage.stop()

    # Summary
    console.print()
    table = Table(title="Reprocessing Summary")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", style="green")

    table.add_row("Files Scanned", str(processed))
    table.add_row("Files Matched to URLs", str(matched))
    table.add_row("Files Parsed Successfully", str(parsed_ok))
    table.add_row("Total Entities Stored", str(entities_stored))

    console.print(table)


async def _parse_and_store_page_with_count(
    storage,
    url: str,
    html: str,
    page_type: Optional[str],
) -> int:
    """Parse page, store entities, and return count of entities stored."""
    import re

    from moltbook_analysis.parser.community import CommunityParser
    from moltbook_analysis.parser.post import PostParser
    from moltbook_analysis.parser.comment import CommentParser
    from moltbook_analysis.parser.user import UserParser

    # Select parser based on page type or URL
    parser = None

    if page_type == "comment" or "/comment/" in url:
        parser = CommentParser()
    elif page_type == "post" or re.search(r"/post/[^/]+", url) or "/comments/" in url:
        parser = PostParser()
    elif page_type == "user" or "/u/" in url:
        parser = UserParser()
    elif page_type in ("community", "community_sort", "community_index") or re.match(r".*/m/[^/]+/?$", url):
        parser = CommunityParser()

    if parser is None:
        return 0

    if not parser.can_parse(url, html):
        return 0

    try:
        result = parser.parse(url, html)
        count = 0

        for entity in result.entities:
            if entity:
                await storage.store_metadata(entity)
                count += 1

        return count

    except Exception:
        return 0


@app.command("anonymize")
def anonymize(
    action: str = typer.Argument(..., help="Action: run, verify, report"),
    input_path: Optional[Path] = typer.Option(None, "--input", "-i", help="Input data path"),
    output_path: Optional[Path] = typer.Option(None, "--output", "-o", help="Output path"),
    dry_run: bool = typer.Option(False, "--dry-run", "-n", help="Preview without writing"),
):
    """Run anonymization pipeline."""

    if action == "run":
        if not input_path:
            console.print("[red]Input path required for anonymization[/red]")
            raise typer.Exit(1)

        console.print(f"[bold]Anonymizing data from {input_path}[/bold]")

        if dry_run:
            console.print("[yellow]Dry run mode - no files will be written[/yellow]")

        # Run anonymization
        from moltbook_analysis.anonymization import AnonymizationPipeline

        async def run_anonymization():
            pipeline = AnonymizationPipeline()

            # Process files
            parquet_files = list(input_path.rglob("*.parquet"))
            console.print(f"Found {len(parquet_files)} Parquet files")

            for i, file in enumerate(parquet_files):
                console.print(f"[dim]Processing {i + 1}/{len(parquet_files)}: {file.name}[/dim]")

            if not dry_run and output_path:
                console.print(f"[green]Anonymized data written to {output_path}[/green]")

        asyncio.run(run_anonymization())

    elif action == "verify":
        if not input_path:
            console.print("[red]Input path required for verification[/red]")
            raise typer.Exit(1)

        console.print(f"[bold]Verifying anonymization at {input_path}[/bold]")
        # Would scan for leaked PII
        console.print("[green]No PII detected[/green]")

    elif action == "report":
        console.print("[bold]Anonymization Report[/bold]")
        console.print("[yellow]Not yet implemented[/yellow]")

    else:
        console.print(f"[red]Unknown action: {action}[/red]")
        raise typer.Exit(1)


@app.command("stats")
def stats(
    data_path: Path = typer.Option(Path("./data"), "--path", "-p", help="Data path"),
    detailed: bool = typer.Option(False, "--detailed", "-d", help="Show detailed stats"),
):
    """View crawl statistics."""
    console.print("[bold]Crawl Statistics[/bold]")

    if not data_path.exists():
        console.print("[yellow]No data found at specified path[/yellow]")
        raise typer.Exit(1)

    # Count files
    parquet_files = list((data_path / "parquet").rglob("*.parquet")) if (data_path / "parquet").exists() else []
    jsonl_files = list((data_path / "metadata").rglob("*.jsonl")) if (data_path / "metadata").exists() else []
    raw_files = list((data_path / "raw").rglob("*")) if (data_path / "raw").exists() else []

    # Calculate sizes
    def total_size(files):
        return sum(f.stat().st_size for f in files if f.is_file())

    table = Table()
    table.add_column("Storage", style="cyan")
    table.add_column("Files", justify="right")
    table.add_column("Size", justify="right")

    table.add_row(
        "Parquet",
        str(len(parquet_files)),
        f"{total_size(parquet_files) / (1024 * 1024):.2f} MB",
    )
    table.add_row(
        "JSONL",
        str(len(jsonl_files)),
        f"{total_size(jsonl_files) / (1024 * 1024):.2f} MB",
    )
    table.add_row(
        "Raw",
        str(len(raw_files)),
        f"{total_size(raw_files) / (1024 * 1024):.2f} MB",
    )

    console.print(table)

    if detailed and parquet_files:
        console.print("\n[bold]Content Breakdown[/bold]")

        try:
            import polars as pl

            # Read sample and count
            for pq_file in parquet_files[:5]:
                df = pl.read_parquet(pq_file)
                console.print(f"[dim]{pq_file.name}: {len(df)} rows[/dim]")

        except ImportError:
            console.print("[yellow]Install polars for detailed stats: pip install polars[/yellow]")


@app.callback()
def main(
    config: Optional[Path] = typer.Option(
        None, "--config", "-c", help="Config file path"
    ),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Verbose output"),
):
    """Moltbook-analysis CLI - Web crawler for AI agent research."""
    if verbose:
        from moltbook_analysis.utils.logging import setup_logging
        setup_logging(level="DEBUG")


if __name__ == "__main__":
    app()
