"""
CLI commands for statistics and analysis.

Provides summary, domain, and timeline analysis commands.
"""

import asyncio
from datetime import datetime
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.panel import Panel
from rich.progress import Progress, SpinnerColumn, TextColumn
from rich.table import Table

from moltbook_analysis.utils.logging import get_logger

logger = get_logger(__name__)
console = Console()

app = typer.Typer(
    name="stats",
    help="Statistics and analysis commands",
    no_args_is_help=True,
)


@app.command("summary")
def summary(
    data_path: Path = typer.Option(
        Path("./data"),
        "--path", "-p",
        help="Data directory to analyze",
    ),
) -> None:
    """Show summary statistics for crawled data."""
    asyncio.run(_show_summary(data_path))


async def _show_summary(data_path: Path) -> None:
    """Generate and display summary statistics."""
    if not data_path.exists():
        console.print(f"[red]Data path not found: {data_path}[/red]")
        raise typer.Exit(1)

    console.print(Panel.fit(
        f"[bold blue]Data Summary[/bold blue]\n"
        f"Path: {data_path}",
        title="Statistics",
    ))

    # File statistics
    file_stats = _get_file_stats(data_path)

    file_table = Table(title="File Statistics")
    file_table.add_column("Type", style="cyan")
    file_table.add_column("Count", style="green")
    file_table.add_column("Size (MB)", style="green")

    file_table.add_row(
        "Parquet files",
        str(file_stats["parquet_count"]),
        f"{file_stats['parquet_size_mb']:.2f}",
    )
    file_table.add_row(
        "JSONL files",
        str(file_stats["jsonl_count"]),
        f"{file_stats['jsonl_size_mb']:.2f}",
    )
    file_table.add_row(
        "Total",
        str(file_stats["parquet_count"] + file_stats["jsonl_count"]),
        f"{file_stats['total_size_mb']:.2f}",
    )

    console.print(file_table)

    # Record statistics
    record_stats = await _get_record_stats(data_path)

    record_table = Table(title="Record Statistics")
    record_table.add_column("Entity Type", style="cyan")
    record_table.add_column("Count", style="green")

    for entity_type, count in sorted(record_stats.items(), key=lambda x: -x[1]):
        record_table.add_row(entity_type, f"{count:,}")

    console.print(record_table)

    # Date range
    date_range = _get_date_range(data_path)
    if date_range["min"] and date_range["max"]:
        console.print(f"\n[bold]Date range:[/bold] {date_range['min']} to {date_range['max']}")


def _get_file_stats(data_path: Path) -> dict:
    """Get file statistics."""
    parquet_files = list(data_path.rglob("*.parquet"))
    jsonl_files = list(data_path.rglob("*.jsonl*"))

    parquet_size = sum(f.stat().st_size for f in parquet_files)
    jsonl_size = sum(f.stat().st_size for f in jsonl_files)

    return {
        "parquet_count": len(parquet_files),
        "jsonl_count": len(jsonl_files),
        "parquet_size_mb": parquet_size / (1024 * 1024),
        "jsonl_size_mb": jsonl_size / (1024 * 1024),
        "total_size_mb": (parquet_size + jsonl_size) / (1024 * 1024),
    }


async def _get_record_stats(data_path: Path) -> dict:
    """Get record counts by entity type."""
    import pyarrow.parquet as pq

    stats = {}

    for pf in data_path.rglob("*.parquet"):
        # Try to get entity type from path
        path_str = str(pf)
        entity_type = "unknown"

        if "type=" in path_str:
            import re
            match = re.search(r"type=([^/]+)", path_str)
            if match:
                entity_type = match.group(1)

        try:
            table = pq.read_table(pf)
            count = table.num_rows
            stats[entity_type] = stats.get(entity_type, 0) + count
        except Exception:
            pass

    return stats


def _get_date_range(data_path: Path) -> dict:
    """Get date range from partition directories."""
    import re

    dates = []

    for item in data_path.rglob("dt=*"):
        match = re.search(r"dt=(\d{4}-\d{2}-\d{2})", str(item))
        if match:
            dates.append(match.group(1))

    if dates:
        return {"min": min(dates), "max": max(dates)}
    return {"min": None, "max": None}


@app.command("domains")
def domains(
    data_path: Path = typer.Option(
        Path("./data"),
        "--path", "-p",
        help="Data directory to analyze",
    ),
    top_n: int = typer.Option(
        20,
        "--top", "-n",
        help="Number of top domains to show",
    ),
) -> None:
    """Show domain statistics."""
    asyncio.run(_show_domains(data_path, top_n))


async def _show_domains(data_path: Path, top_n: int) -> None:
    """Show domain statistics."""
    import pyarrow.parquet as pq
    from urllib.parse import urlparse
    from collections import Counter

    domain_counts = Counter()

    # Look for crawl observations or content items with URLs
    for pf in data_path.rglob("*.parquet"):
        try:
            table = pq.read_table(pf)
            df = table.to_pandas()

            # Check for URL columns
            url_columns = [c for c in df.columns if "url" in c.lower()]

            for col in url_columns:
                for url in df[col].dropna():
                    try:
                        parsed = urlparse(str(url))
                        if parsed.netloc:
                            domain_counts[parsed.netloc] += 1
                    except Exception:
                        pass
        except Exception:
            pass

    if not domain_counts:
        console.print("[yellow]No URL data found[/yellow]")
        return

    table = Table(title=f"Top {top_n} Domains")
    table.add_column("Domain", style="cyan")
    table.add_column("Count", style="green")
    table.add_column("Percentage", style="yellow")

    total = sum(domain_counts.values())

    for domain, count in domain_counts.most_common(top_n):
        pct = (count / total) * 100
        table.add_row(domain, f"{count:,}", f"{pct:.1f}%")

    console.print(table)
    console.print(f"\n[bold]Total domains:[/bold] {len(domain_counts)}")
    console.print(f"[bold]Total URLs:[/bold] {total:,}")


@app.command("timeline")
def timeline(
    data_path: Path = typer.Option(
        Path("./data"),
        "--path", "-p",
        help="Data directory to analyze",
    ),
    period: str = typer.Option(
        "day",
        "--period",
        help="Aggregation period (hour, day, week, month)",
    ),
) -> None:
    """Show timeline of crawled data."""
    asyncio.run(_show_timeline(data_path, period))


async def _show_timeline(data_path: Path, period: str) -> None:
    """Show timeline statistics."""
    import pyarrow.parquet as pq
    from collections import Counter

    date_counts = Counter()

    for pf in data_path.rglob("*.parquet"):
        try:
            table = pq.read_table(pf)
            df = table.to_pandas()

            # Look for timestamp columns
            time_columns = [c for c in df.columns if any(t in c.lower() for t in ["time", "date", "at"])]

            for col in time_columns:
                for val in df[col].dropna():
                    try:
                        if isinstance(val, str):
                            dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
                        elif hasattr(val, "isoformat"):
                            dt = val
                        else:
                            continue

                        if period == "hour":
                            key = dt.strftime("%Y-%m-%d %H:00")
                        elif period == "day":
                            key = dt.strftime("%Y-%m-%d")
                        elif period == "week":
                            key = dt.strftime("%Y-W%W")
                        elif period == "month":
                            key = dt.strftime("%Y-%m")
                        else:
                            key = dt.strftime("%Y-%m-%d")

                        date_counts[key] += 1
                    except Exception:
                        pass
        except Exception:
            pass

    if not date_counts:
        console.print("[yellow]No timestamp data found[/yellow]")
        return

    table = Table(title=f"Timeline ({period})")
    table.add_column("Period", style="cyan")
    table.add_column("Count", style="green")
    table.add_column("Bar", style="blue")

    max_count = max(date_counts.values())

    for date_key in sorted(date_counts.keys()):
        count = date_counts[date_key]
        bar_width = int((count / max_count) * 30)
        bar = "█" * bar_width

        table.add_row(date_key, f"{count:,}", bar)

    console.print(table)
    console.print(f"\n[bold]Total records:[/bold] {sum(date_counts.values()):,}")


@app.command("actors")
def actors(
    data_path: Path = typer.Option(
        Path("./data"),
        "--path", "-p",
        help="Data directory to analyze",
    ),
    top_n: int = typer.Option(
        20,
        "--top", "-n",
        help="Number of top actors to show",
    ),
) -> None:
    """Show actor statistics."""
    asyncio.run(_show_actors(data_path, top_n))


async def _show_actors(data_path: Path, top_n: int) -> None:
    """Show actor statistics."""
    import pyarrow.parquet as pq
    from collections import Counter

    actor_posts = Counter()
    actor_comments = Counter()

    for pf in data_path.rglob("*.parquet"):
        try:
            table = pq.read_table(pf)
            df = table.to_pandas()

            if "author_source_id" in df.columns:
                source_kind = df.get("source_kind", "unknown")

                for _, row in df.iterrows():
                    author = row.get("author_source_id")
                    kind = row.get("source_kind", "unknown")

                    if author:
                        if kind == "post":
                            actor_posts[author] += 1
                        elif kind == "comment":
                            actor_comments[author] += 1
        except Exception:
            pass

    all_actors = set(actor_posts.keys()) | set(actor_comments.keys())

    if not all_actors:
        console.print("[yellow]No actor data found[/yellow]")
        return

    # Combine stats
    actor_stats = []
    for actor in all_actors:
        posts = actor_posts.get(actor, 0)
        comments = actor_comments.get(actor, 0)
        total = posts + comments
        actor_stats.append((actor, posts, comments, total))

    # Sort by total activity
    actor_stats.sort(key=lambda x: -x[3])

    table = Table(title=f"Top {top_n} Actors")
    table.add_column("Actor ID", style="cyan")
    table.add_column("Posts", style="green")
    table.add_column("Comments", style="yellow")
    table.add_column("Total", style="bold")

    for actor, posts, comments, total in actor_stats[:top_n]:
        table.add_row(
            actor[:20] + "..." if len(actor) > 20 else actor,
            str(posts),
            str(comments),
            str(total),
        )

    console.print(table)
    console.print(f"\n[bold]Total actors:[/bold] {len(all_actors)}")
    console.print(f"[bold]Total posts:[/bold] {sum(actor_posts.values()):,}")
    console.print(f"[bold]Total comments:[/bold] {sum(actor_comments.values()):,}")


@app.command("communities")
def communities(
    data_path: Path = typer.Option(
        Path("./data"),
        "--path", "-p",
        help="Data directory to analyze",
    ),
    top_n: int = typer.Option(
        20,
        "--top", "-n",
        help="Number of top communities to show",
    ),
) -> None:
    """Show community statistics."""
    asyncio.run(_show_communities(data_path, top_n))


async def _show_communities(data_path: Path, top_n: int) -> None:
    """Show community statistics."""
    import pyarrow.parquet as pq
    from collections import Counter

    community_posts = Counter()
    community_comments = Counter()

    for pf in data_path.rglob("*.parquet"):
        try:
            table = pq.read_table(pf)
            df = table.to_pandas()

            if "community_source_id" in df.columns:
                for _, row in df.iterrows():
                    community = row.get("community_source_id")
                    kind = row.get("source_kind", "unknown")

                    if community:
                        if kind == "post":
                            community_posts[community] += 1
                        elif kind == "comment":
                            community_comments[community] += 1
        except Exception:
            pass

    all_communities = set(community_posts.keys()) | set(community_comments.keys())

    if not all_communities:
        console.print("[yellow]No community data found[/yellow]")
        return

    # Combine stats
    community_stats = []
    for community in all_communities:
        posts = community_posts.get(community, 0)
        comments = community_comments.get(community, 0)
        total = posts + comments
        community_stats.append((community, posts, comments, total))

    # Sort by total activity
    community_stats.sort(key=lambda x: -x[3])

    table = Table(title=f"Top {top_n} Communities")
    table.add_column("Community", style="cyan")
    table.add_column("Posts", style="green")
    table.add_column("Comments", style="yellow")
    table.add_column("Total", style="bold")

    for community, posts, comments, total in community_stats[:top_n]:
        # Clean up community name
        name = community.replace("m_", "m/") if community.startswith("m_") else community
        table.add_row(name, str(posts), str(comments), str(total))

    console.print(table)
    console.print(f"\n[bold]Total communities:[/bold] {len(all_communities)}")


@app.command("duplicates")
def duplicates(
    data_path: Path = typer.Option(
        Path("./data"),
        "--path", "-p",
        help="Data directory to analyze",
    ),
) -> None:
    """Show duplicate content statistics."""
    asyncio.run(_show_duplicates(data_path))


async def _show_duplicates(data_path: Path) -> None:
    """Show duplicate statistics."""
    import pyarrow.parquet as pq
    from collections import Counter

    content_hashes = Counter()
    url_hashes = Counter()

    for pf in data_path.rglob("*.parquet"):
        try:
            table = pq.read_table(pf)
            df = table.to_pandas()

            if "content_hash" in df.columns:
                for h in df["content_hash"].dropna():
                    content_hashes[h] += 1

            if "canonical_url" in df.columns:
                for url in df["canonical_url"].dropna():
                    url_hashes[url] += 1
        except Exception:
            pass

    # Calculate duplicates
    content_duplicates = sum(1 for h, c in content_hashes.items() if c > 1)
    content_total_dupes = sum(c - 1 for h, c in content_hashes.items() if c > 1)

    url_duplicates = sum(1 for u, c in url_hashes.items() if c > 1)
    url_total_dupes = sum(c - 1 for u, c in url_hashes.items() if c > 1)

    table = Table(title="Duplicate Analysis")
    table.add_column("Metric", style="cyan")
    table.add_column("Content Hash", style="green")
    table.add_column("URL", style="yellow")

    table.add_row(
        "Unique items",
        str(len(content_hashes)),
        str(len(url_hashes)),
    )
    table.add_row(
        "Items with duplicates",
        str(content_duplicates),
        str(url_duplicates),
    )
    table.add_row(
        "Total duplicate records",
        str(content_total_dupes),
        str(url_total_dupes),
    )

    dupe_rate_content = (content_total_dupes / max(sum(content_hashes.values()), 1)) * 100
    dupe_rate_url = (url_total_dupes / max(sum(url_hashes.values()), 1)) * 100

    table.add_row(
        "Duplicate rate",
        f"{dupe_rate_content:.2f}%",
        f"{dupe_rate_url:.2f}%",
    )

    console.print(table)


@app.command("health")
def health(
    data_path: Path = typer.Option(
        Path("./data"),
        "--path", "-p",
        help="Data directory to analyze",
    ),
) -> None:
    """Check data health and integrity."""
    asyncio.run(_check_health(data_path))


async def _check_health(data_path: Path) -> None:
    """Check data health."""
    import pyarrow.parquet as pq

    issues = []
    warnings = []

    console.print("[bold]Checking data health...[/bold]\n")

    # Check Parquet files
    parquet_files = list(data_path.rglob("*.parquet"))

    with Progress(SpinnerColumn(), TextColumn("{task.description}"), console=console) as progress:
        task = progress.add_task("Validating files...", total=len(parquet_files))

        for pf in parquet_files:
            try:
                # Try to read the file
                table = pq.read_table(pf)

                # Check for empty files
                if table.num_rows == 0:
                    warnings.append(f"Empty file: {pf}")

                # Check for null columns
                for col in table.column_names:
                    null_count = table[col].null_count
                    if null_count == table.num_rows:
                        warnings.append(f"All-null column '{col}' in {pf.name}")

            except Exception as e:
                issues.append(f"Corrupt file {pf}: {e}")

            progress.advance(task)

    # Print results
    if issues:
        console.print("\n[red bold]Issues Found:[/red bold]")
        for issue in issues:
            console.print(f"  [red]✗[/red] {issue}")

    if warnings:
        console.print("\n[yellow bold]Warnings:[/yellow bold]")
        for warning in warnings:
            console.print(f"  [yellow]⚠[/yellow] {warning}")

    if not issues and not warnings:
        console.print("\n[green]✓ All checks passed![/green]")
    else:
        console.print(f"\n[bold]Summary:[/bold] {len(issues)} issues, {len(warnings)} warnings")
