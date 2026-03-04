"""
CLI commands for crawl operations.

Provides start, stop, status, and checkpoint commands.
"""

import asyncio
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.live import Live
from rich.panel import Panel
from rich.progress import (
    BarColumn,
    Progress,
    SpinnerColumn,
    TaskProgressColumn,
    TextColumn,
    TimeElapsedColumn,
)
from rich.table import Table

from moltbook_analysis.utils.logging import get_logger

logger = get_logger(__name__)
console = Console()

app = typer.Typer(
    name="crawl",
    help="Crawl management commands",
    no_args_is_help=True,
)


@app.command("start")
def start(
    seeds: Optional[list[str]] = typer.Option(
        None,
        "--seeds", "-s",
        help="Seed URLs to start crawling from",
    ),
    output: Path = typer.Option(
        Path("./data"),
        "--output", "-o",
        help="Output directory for crawled data",
    ),
    resume: bool = typer.Option(
        False,
        "--resume", "-r",
        help="Resume from last checkpoint",
    ),
    config: Optional[Path] = typer.Option(
        None,
        "--config", "-c",
        help="Configuration file path",
    ),
    max_pages: Optional[int] = typer.Option(
        None,
        "--max-pages", "-m",
        help="Maximum pages to crawl (unlimited if not specified)",
    ),
    concurrency: int = typer.Option(
        5,
        "--concurrency", "-j",
        help="Number of concurrent workers",
    ),
    rate_limit: float = typer.Option(
        1.0,
        "--rate-limit",
        help="Requests per second limit",
    ),
) -> None:
    """Start the crawler."""
    try:
        asyncio.run(_start_crawl(
            seeds=seeds,
            output=output,
            resume=resume,
            config=config,
            max_pages=max_pages,
            concurrency=concurrency,
            rate_limit=rate_limit,
        ))
    except KeyboardInterrupt:
        console.print("\n[yellow]Crawl interrupted by user[/yellow]")
    except Exception as e:
        console.print(f"[red]Error: {e}[/red]")
        raise typer.Exit(1)


async def _start_crawl(
    seeds: Optional[list[str]],
    output: Path,
    resume: bool,
    config: Optional[Path],
    max_pages: Optional[int],
    concurrency: int,
    rate_limit: float,
) -> None:
    """Async implementation of start command."""
    from moltbook_analysis.config.settings import Settings
    from moltbook_analysis.crawler.engine import CrawlerEngine
    from moltbook_analysis.frontier.manager import FrontierManager
    from moltbook_analysis.storage.manager import StorageManager

    # Load configuration
    if config:
        settings = Settings.load_from_yaml(config)
    else:
        settings = Settings()

    # Override with CLI options
    settings.crawler.max_concurrent = concurrency
    settings.crawler.requests_per_second = rate_limit
    settings.storage.base_path = output

    console.print(Panel.fit(
        "[bold blue]Moltbook-analysis Crawler[/bold blue]\n"
        f"Output: {output}\n"
        f"Concurrency: {concurrency}\n"
        f"Rate limit: {rate_limit} req/s",
        title="Configuration",
    ))

    # Initialize components
    output.mkdir(parents=True, exist_ok=True)

    frontier = FrontierManager(settings.frontier, settings.redis)
    storage = StorageManager(settings.storage)
    engine = CrawlerEngine(
        frontier=frontier,
        storage=storage,
        settings=settings.crawler,
    )

    # Initialize or resume
    if resume:
        checkpoint_dir = output / "checkpoints"
        if checkpoint_dir.exists():
            checkpoints = sorted(checkpoint_dir.glob("checkpoint_*.json"))
            if checkpoints:
                latest = checkpoints[-1]
                console.print(f"[green]Resuming from checkpoint: {latest.name}[/green]")
                await engine.load_checkpoint(latest)
            else:
                console.print("[yellow]No checkpoints found, starting fresh[/yellow]")
    elif seeds:
        console.print(f"[green]Initializing with {len(seeds)} seed URLs[/green]")
        await frontier.initialize(seeds)
    else:
        # Default seed
        default_seed = "https://moltbook.com/m"
        console.print(f"[yellow]No seeds provided, using default: {default_seed}[/yellow]")
        await frontier.initialize([default_seed])

    # Start crawling with progress display
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        TimeElapsedColumn(),
        console=console,
    ) as progress:
        if max_pages:
            task = progress.add_task("Crawling...", total=max_pages)
        else:
            task = progress.add_task("Crawling...", total=None)

        async def update_progress():
            while engine.is_running:
                stats = engine.get_statistics()
                completed = stats.get("pages_crawled", 0)
                progress.update(task, completed=completed)
                await asyncio.sleep(1)

        # Start progress updater
        progress_task = asyncio.create_task(update_progress())

        try:
            await engine.start()

            # Wait for completion or max pages
            while engine.is_running:
                if max_pages:
                    stats = engine.get_statistics()
                    if stats.get("pages_crawled", 0) >= max_pages:
                        console.print(f"\n[green]Reached max pages limit: {max_pages}[/green]")
                        break
                await asyncio.sleep(1)

        finally:
            progress_task.cancel()
            await engine.stop(save_checkpoint=True)

    # Print final statistics
    stats = engine.get_statistics()
    _print_crawl_stats(stats)


@app.command("stop")
def stop(
    output: Path = typer.Option(
        Path("./data"),
        "--output", "-o",
        help="Output directory containing crawl state",
    ),
    force: bool = typer.Option(
        False,
        "--force", "-f",
        help="Force stop without checkpointing",
    ),
) -> None:
    """Stop a running crawl gracefully."""
    pid_file = output / ".crawler.pid"

    if not pid_file.exists():
        console.print("[yellow]No running crawl found[/yellow]")
        return

    try:
        import os
        import signal

        pid = int(pid_file.read_text().strip())

        if force:
            os.kill(pid, signal.SIGKILL)
            console.print(f"[red]Force killed process {pid}[/red]")
        else:
            os.kill(pid, signal.SIGTERM)
            console.print(f"[green]Sent stop signal to process {pid}[/green]")

        pid_file.unlink()

    except ProcessLookupError:
        console.print("[yellow]Process not found, cleaning up[/yellow]")
        pid_file.unlink()
    except Exception as e:
        console.print(f"[red]Error stopping crawl: {e}[/red]")
        raise typer.Exit(1)


@app.command("status")
def status(
    output: Path = typer.Option(
        Path("./data"),
        "--output", "-o",
        help="Output directory containing crawl state",
    ),
) -> None:
    """Show crawl status."""
    asyncio.run(_show_status(output))


async def _show_status(output: Path) -> None:
    """Async implementation of status command."""
    checkpoint_dir = output / "checkpoints"

    if not output.exists():
        console.print("[yellow]Data directory not found[/yellow]")
        return

    table = Table(title="Crawl Status")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", style="green")

    # Check for running process
    pid_file = output / ".crawler.pid"
    if pid_file.exists():
        pid = pid_file.read_text().strip()
        table.add_row("Status", f"Running (PID: {pid})")
    else:
        table.add_row("Status", "Stopped")

    # Count files
    parquet_files = list(output.rglob("*.parquet"))
    jsonl_files = list(output.rglob("*.jsonl*"))

    table.add_row("Parquet files", str(len(parquet_files)))
    table.add_row("JSONL files", str(len(jsonl_files)))

    # Calculate total size
    total_size = sum(f.stat().st_size for f in parquet_files + jsonl_files)
    table.add_row("Total size", f"{total_size / (1024 * 1024):.2f} MB")

    # Latest checkpoint
    if checkpoint_dir.exists():
        checkpoints = sorted(checkpoint_dir.glob("checkpoint_*.json"))
        if checkpoints:
            latest = checkpoints[-1]
            table.add_row("Latest checkpoint", latest.name)
            table.add_row("Checkpoint time", latest.stat().st_mtime.__str__())
        else:
            table.add_row("Latest checkpoint", "None")
    else:
        table.add_row("Latest checkpoint", "None")

    console.print(table)


@app.command("checkpoint")
def checkpoint(
    output: Path = typer.Option(
        Path("./data"),
        "--output", "-o",
        help="Output directory containing crawl state",
    ),
) -> None:
    """Force save a checkpoint."""
    pid_file = output / ".crawler.pid"

    if not pid_file.exists():
        console.print("[yellow]No running crawl found[/yellow]")
        return

    try:
        import os
        import signal

        pid = int(pid_file.read_text().strip())
        os.kill(pid, signal.SIGUSR1)  # Custom signal for checkpoint
        console.print(f"[green]Checkpoint signal sent to process {pid}[/green]")

    except ProcessLookupError:
        console.print("[red]Process not found[/red]")
        pid_file.unlink()
    except Exception as e:
        console.print(f"[red]Error: {e}[/red]")
        raise typer.Exit(1)


@app.command("resume")
def resume(
    output: Path = typer.Option(
        Path("./data"),
        "--output", "-o",
        help="Output directory for crawled data",
    ),
    checkpoint_file: Optional[Path] = typer.Option(
        None,
        "--checkpoint",
        help="Specific checkpoint file to resume from",
    ),
) -> None:
    """Resume crawl from checkpoint."""
    # This is essentially start --resume but more explicit
    start(
        seeds=None,
        output=output,
        resume=True,
        config=None,
        max_pages=None,
        concurrency=5,
        rate_limit=1.0,
    )


def _print_crawl_stats(stats: dict) -> None:
    """Print crawl statistics table."""
    table = Table(title="Crawl Statistics")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", style="green")

    table.add_row("Pages crawled", str(stats.get("pages_crawled", 0)))
    table.add_row("Pages failed", str(stats.get("pages_failed", 0)))
    table.add_row("URLs in queue", str(stats.get("urls_queued", 0)))
    table.add_row("Duplicates skipped", str(stats.get("duplicates_skipped", 0)))
    table.add_row("Total time", f"{stats.get('elapsed_seconds', 0):.1f}s")

    if stats.get("pages_crawled", 0) > 0:
        pages_per_sec = stats["pages_crawled"] / max(stats.get("elapsed_seconds", 1), 1)
        table.add_row("Pages/second", f"{pages_per_sec:.2f}")

    console.print(table)
