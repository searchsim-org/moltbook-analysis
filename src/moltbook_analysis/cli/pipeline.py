"""
CLI commands for running the full data processing and evaluation pipeline.

Provides:
- pipeline run: Process new data and run all evaluations
- pipeline convert: Only convert crawled files to structured data
- pipeline evaluate: Only run evaluation scripts
- pipeline trends: Report trend changes
"""

import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path
import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

app = typer.Typer(
    name="pipeline",
    help="Full data processing and evaluation pipeline",
    no_args_is_help=True,
)

# Project paths - resolve from current working directory or find project root
def find_project_root() -> Path:
    """Find the project root directory."""
    # Try current working directory first
    cwd = Path.cwd()

    # Check if we're in the project root
    if (cwd / "pyproject.toml").exists():
        return cwd

    # Walk up from the file location
    current = Path(__file__).resolve().parent
    for _ in range(10):
        if (current / "pyproject.toml").exists():
            return current
        current = current.parent

    # Fall back to cwd
    return cwd


PROJECT_ROOT = find_project_root()
DATA_DIR = PROJECT_ROOT / "data"
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
EVAL_DIR = PROJECT_ROOT / "eval"
EVAL_IDENT_DIR = PROJECT_ROOT / "eval_identifiability"
EVAL_INFOFLOW_DIR = PROJECT_ROOT / "eval_infoflow"
EVAL_MICRODATA_DIR = PROJECT_ROOT / "eval_microdata"
OPENCRAW_DIR = PROJECT_ROOT / "opencraw"


def print_header(title: str):
    """Print formatted header."""
    console.print()
    console.print(Panel.fit(f"[bold blue]{title}[/]"))


def print_step(step: int, total: int, description: str):
    """Print step indicator."""
    console.print(f"\n[cyan][{step}/{total}][/] {description}")
    console.print("-" * 50)


def run_script(script_path: Path, description: str, timeout: int = 600) -> tuple[bool, str]:
    """Run a Python script and return (success, output_summary)."""
    console.print(f"  [dim]Running: {script_path.name}[/]")

    try:
        result = subprocess.run(
            [sys.executable, str(script_path)],
            capture_output=True,
            text=True,
            cwd=str(PROJECT_ROOT),
            timeout=timeout
        )

        output_lines = result.stdout.strip().split("\n") if result.stdout else []
        summary_start = max(0, len(output_lines) - 5)
        summary = "\n".join(output_lines[summary_start:])

        if result.returncode != 0:
            error_msg = result.stderr[:200] if result.stderr else "Unknown error"
            console.print(f"  [red]✗ FAILED[/]: {description}")
            console.print(f"  [dim red]{error_msg}[/]")
            return False, error_msg

        console.print(f"  [green]✓ SUCCESS[/]: {description}")
        return True, summary

    except subprocess.TimeoutExpired:
        console.print(f"  [red]✗ TIMEOUT[/]: {description}")
        return False, "Script timed out"
    except Exception as e:
        console.print(f"  [red]✗ ERROR[/]: {description} - {e}")
        return False, str(e)


def get_stats_snapshot() -> dict:
    """Get current stats from stats.json."""
    stats_path = DATA_DIR / "stats.json"
    if stats_path.exists():
        with open(stats_path) as f:
            return json.load(f)
    return {}


def save_stats_history(stats: dict, history_path: Path):
    """Append stats to history file for trend tracking."""
    history_path.parent.mkdir(parents=True, exist_ok=True)

    entry = {
        "timestamp": datetime.now().isoformat(),
        **stats
    }

    with open(history_path, "a") as f:
        f.write(json.dumps(entry) + "\n")


def load_stats_history(history_path: Path, limit: int = 10) -> list[dict]:
    """Load recent stats history entries."""
    if not history_path.exists():
        return []

    entries = []
    with open(history_path) as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    continue

    return entries[-limit:]


def detect_trend_changes(current: dict, history: list[dict]) -> list[str]:
    """Detect significant trend changes."""
    if len(history) < 2:
        return ["Not enough history data for trend analysis"]

    changes = []
    prev = history[-1]

    # Keys to track
    metrics = ["posts", "comments", "agents", "submolts", "profiles"]

    for metric in metrics:
        if metric in current and metric in prev:
            curr_val = current[metric]
            prev_val = prev[metric]

            if prev_val > 0:
                pct_change = ((curr_val - prev_val) / prev_val) * 100

                if abs(pct_change) > 10:
                    direction = "increased" if pct_change > 0 else "decreased"
                    changes.append(
                        f"[yellow]{metric}[/] {direction} by {abs(pct_change):.1f}% "
                        f"({prev_val:,} → {curr_val:,})"
                    )

    # Check for new data
    if "posts" in current and "posts" in prev:
        new_posts = current["posts"] - prev["posts"]
        if new_posts > 0:
            changes.append(f"[green]+{new_posts:,} new posts[/] added")

    return changes if changes else ["No significant trend changes detected"]


def count_new_crawled_files() -> tuple[int, list[str]]:
    """Count newly crawled files not yet processed."""
    raw_dir = OPENCRAW_DIR / "data" / "raw"

    if not raw_dir.exists():
        return 0, []

    date_dirs = []
    total_files = 0

    for date_dir in sorted(raw_dir.iterdir()):
        if date_dir.is_dir() and date_dir.name.startswith("dt="):
            html_files = list(date_dir.glob("*.html"))
            if html_files:
                date_dirs.append(f"{date_dir.name}: {len(html_files)} files")
                total_files += len(html_files)

    return total_files, date_dirs


def update_stats_json():
    """Update stats.json with current counts."""
    import os

    stats = {
        "posts": 0,
        "comments": 0,
        "posts_with_comments": 0,
        "agents": 0,
        "submolts": 0,
        "submolts_meta": 0,
        "updated_at": datetime.now().isoformat() + "Z"
    }

    # Count submolts directories
    submolts_dir = DATA_DIR / "submolts"
    if submolts_dir.exists():
        stats["submolts"] = sum(1 for d in submolts_dir.iterdir() if d.is_dir())

        # Count posts
        post_count = 0
        comment_count = 0
        posts_with_comments = 0

        for submolt in submolts_dir.iterdir():
            if submolt.is_dir():
                for year_dir in submolt.iterdir():
                    if year_dir.is_dir():
                        for month_dir in year_dir.iterdir():
                            if month_dir.is_dir():
                                for post_file in month_dir.glob("*.json"):
                                    post_count += 1
                                    try:
                                        with open(post_file) as f:
                                            post_data = json.load(f)
                                            comments = post_data.get("comments", [])
                                            if comments:
                                                posts_with_comments += 1
                                                comment_count += len(comments)
                                    except (json.JSONDecodeError, IOError):
                                        pass

        stats["posts"] = post_count
        stats["comments"] = comment_count
        stats["posts_with_comments"] = posts_with_comments

    # Count profiles
    profiles_dir = DATA_DIR / "profiles"
    if profiles_dir.exists():
        stats["agents"] = sum(1 for f in profiles_dir.glob("*.json"))

    # Count submolts_meta
    meta_dir = DATA_DIR / "submolts_meta"
    if meta_dir.exists():
        stats["submolts_meta"] = sum(1 for f in meta_dir.glob("*.json"))

    # Save stats
    stats_path = DATA_DIR / "stats.json"
    with open(stats_path, "w") as f:
        json.dump(stats, f, indent=2)

    return stats


@app.command("run")
def run_pipeline(
    skip_convert: bool = typer.Option(
        False, "--skip-convert", "-s",
        help="Skip data conversion step"
    ),
    skip_eval: bool = typer.Option(
        False, "--skip-eval", "-e",
        help="Skip evaluation scripts"
    ),
    skip_figures: bool = typer.Option(
        False, "--skip-figures", "-f",
        help="Skip figure generation"
    ),
    eval_only: str = typer.Option(
        None, "--eval-only",
        help="Run only specific evaluation: main, identifiability, infoflow, microdata"
    ),
    verbose: bool = typer.Option(  # noqa: ARG001
        False, "--verbose", "-v",
        help="Show verbose output"
    ),
):
    """
    Run the full data processing and evaluation pipeline.

    This command:
    1. Converts newly crawled files to structured data
    2. Updates stats.json
    3. Runs all evaluation scripts
    4. Generates figures
    5. Reports trend changes
    """
    start_time = datetime.now()

    print_header("MOLTBOOK_ANALYSIS DATA PIPELINE")
    console.print(f"[dim]Started: {start_time.strftime('%Y-%m-%d %H:%M:%S')}[/]")
    console.print(f"[dim]Project: {PROJECT_ROOT}[/]")

    # Track results
    results = {
        "convert": {"skipped": skip_convert, "steps": {}},
        "evaluate": {"skipped": skip_eval, "steps": {}},
        "figures": {"skipped": skip_figures, "steps": {}},
    }

    # Get stats before processing
    stats_before = get_stats_snapshot()
    history_path = DATA_DIR / ".pipeline_history.jsonl"

    # === STEP 1: Check for new crawled files ===
    print_step(1, 5, "Checking for new crawled data")

    total_files, date_dirs = count_new_crawled_files()
    console.print(f"  Found {total_files} raw HTML files in opencraw/data/raw/")
    for dd in date_dirs[-5:]:
        console.print(f"    [dim]{dd}[/]")

    # === STEP 2: Convert crawled files ===
    if not skip_convert:
        print_step(2, 5, "Converting crawled data to structured format")

        conversion_scripts = [
            ("convert_opencraw_to_submolts.py", "Convert HTML → submolts"),
            ("convert_profiles_to_json.py", "Convert HTML → profiles"),
            ("convert_submolts_to_json.py", "Convert HTML → submolts_meta"),
        ]

        for script_name, description in conversion_scripts:
            script_path = SCRIPTS_DIR / script_name
            if script_path.exists():
                success, _ = run_script(script_path, description, timeout=1200)
                results["convert"]["steps"][script_name] = success
            else:
                console.print(f"  [yellow]⚠ Script not found: {script_name}[/]")
                results["convert"]["steps"][script_name] = None

        # Update stats.json after conversion
        console.print("\n  [dim]Updating stats.json...[/]")
        stats_after_convert = update_stats_json()
        console.print(f"  [dim]Posts: {stats_after_convert['posts']:,}, "
                     f"Comments: {stats_after_convert['comments']:,}, "
                     f"Agents: {stats_after_convert['agents']:,}[/]")
    else:
        console.print("\n[yellow]Skipping conversion step[/]")

    # === STEP 3: Run evaluation scripts ===
    if not skip_eval:
        print_step(3, 5, "Running evaluation scripts")

        evaluations = []

        if eval_only is None or eval_only == "main":
            evaluations.append(("Main eval", EVAL_DIR / "scripts" / "run_all.py"))

        if eval_only is None or eval_only == "identifiability":
            evaluations.append(("Identifiability", EVAL_IDENT_DIR / "run_evaluation.py"))

        if eval_only is None or eval_only == "infoflow":
            evaluations.append(("Information Flow", EVAL_INFOFLOW_DIR / "run_evaluation.py"))

        if eval_only is None or eval_only == "microdata":
            evaluations.append(("Microdata", EVAL_MICRODATA_DIR / "run_evaluation.py"))

        for eval_name, script_path in evaluations:
            if script_path.exists():
                success, _ = run_script(script_path, eval_name, timeout=1800)
                results["evaluate"]["steps"][eval_name] = success
            else:
                console.print(f"  [yellow]⚠ Script not found: {script_path.name}[/]")
                results["evaluate"]["steps"][eval_name] = None
    else:
        console.print("\n[yellow]Skipping evaluation step[/]")

    # === STEP 4: Generate figures ===
    if not skip_figures and not skip_eval:
        print_step(4, 5, "Generating figures")

        figure_scripts = [
            ("Main figures", EVAL_DIR / "scripts" / "generate_figures.py"),
            ("Agentic figures", EVAL_DIR / "scripts" / "generate_agentic_figures.py"),
            ("Comparative figures", EVAL_DIR / "scripts" / "generate_comparative_figures.py"),
            ("Security figures", EVAL_DIR / "scripts" / "generate_security_figures.py"),
            ("Identifiability figures", EVAL_IDENT_DIR / "scripts" / "generate_figures.py"),
            ("Infoflow figures", EVAL_INFOFLOW_DIR / "scripts" / "generate_figures.py"),
            ("Microdata figures", EVAL_MICRODATA_DIR / "scripts" / "generate_figures.py"),
        ]

        for fig_name, script_path in figure_scripts:
            if script_path.exists():
                success, _ = run_script(script_path, fig_name, timeout=300)
                results["figures"]["steps"][fig_name] = success
            else:
                results["figures"]["steps"][fig_name] = None
    else:
        console.print("\n[yellow]Skipping figure generation[/]")

    # === STEP 5: Report trend changes ===
    print_step(5, 5, "Analyzing trends")

    stats_after = get_stats_snapshot()
    history = load_stats_history(history_path)

    # Save current stats to history
    save_stats_history(stats_after, history_path)

    # Detect changes
    if stats_before:
        trend_changes = detect_trend_changes(stats_after, [stats_before] + history)
    else:
        trend_changes = detect_trend_changes(stats_after, history)

    console.print("\n[bold]Trend Analysis:[/]")
    for change in trend_changes:
        console.print(f"  • {change}")

    # === SUMMARY ===
    print_header("PIPELINE COMPLETE")

    duration = datetime.now() - start_time
    console.print(f"[dim]Finished: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}[/]")
    console.print(f"[dim]Duration: {duration.total_seconds():.1f} seconds[/]")

    # Results table
    table = Table(title="Step Results")
    table.add_column("Step", style="cyan")
    table.add_column("Status", style="green")
    table.add_column("Details")

    for phase, data in results.items():
        if data["skipped"]:
            table.add_row(phase.capitalize(), "[yellow]SKIPPED[/]", "-")
        else:
            steps = data["steps"]
            passed = sum(1 for v in steps.values() if v is True)
            failed = sum(1 for v in steps.values() if v is False)
            skipped = sum(1 for v in steps.values() if v is None)

            if failed > 0:
                status = f"[red]{passed}/{len(steps)} passed[/]"
            else:
                status = f"[green]{passed}/{len(steps)} passed[/]"

            details = f"{failed} failed, {skipped} skipped" if failed or skipped else "All successful"
            table.add_row(phase.capitalize(), status, details)

    console.print(table)

    # Current stats
    console.print("\n[bold]Current Dataset:[/]")
    console.print(f"  Posts: {stats_after.get('posts', 0):,}")
    console.print(f"  Comments: {stats_after.get('comments', 0):,}")
    console.print(f"  Agents: {stats_after.get('agents', 0):,}")
    console.print(f"  Communities: {stats_after.get('submolts', 0):,}")

    # Output locations
    console.print("\n[bold]Output Locations:[/]")
    console.print(f"  Data: {DATA_DIR}")
    console.print(f"  Main results: {EVAL_DIR / 'results'}")
    console.print(f"  Main figures: {EVAL_DIR / 'figures'}")

    # Check for failures
    all_passed = all(
        v is True or v is None
        for data in results.values()
        for v in data.get("steps", {}).values()
    )

    if all_passed:
        console.print("\n[green bold]✓ Pipeline completed successfully![/]")
        raise typer.Exit(0)
    else:
        console.print("\n[yellow bold]⚠ Pipeline completed with some failures[/]")
        raise typer.Exit(1)


@app.command("convert")
def convert_only(
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Verbose output"),  # noqa: ARG001
):
    """
    Run only the data conversion step.

    Converts crawled HTML files to structured JSON data.
    """
    print_header("DATA CONVERSION")

    conversion_scripts = [
        ("convert_opencraw_to_submolts.py", "Convert HTML → submolts"),
        ("convert_profiles_to_json.py", "Convert HTML → profiles"),
        ("convert_submolts_to_json.py", "Convert HTML → submolts_meta"),
    ]

    for i, (script_name, description) in enumerate(conversion_scripts, 1):
        print_step(i, len(conversion_scripts), description)
        script_path = SCRIPTS_DIR / script_name

        if script_path.exists():
            run_script(script_path, description, timeout=1200)
        else:
            console.print(f"  [yellow]⚠ Script not found: {script_name}[/]")

    # Update stats
    console.print("\n[dim]Updating stats.json...[/]")
    stats = update_stats_json()

    console.print("\n[bold]Updated Stats:[/]")
    console.print(f"  Posts: {stats['posts']:,}")
    console.print(f"  Comments: {stats['comments']:,}")
    console.print(f"  Agents: {stats['agents']:,}")
    console.print(f"  Communities: {stats['submolts']:,}")


@app.command("evaluate")
def evaluate_only(
    which: str = typer.Option(
        "all", "--which", "-w",
        help="Which evaluation: all, main, identifiability, infoflow, microdata"
    ),
    figures_only: bool = typer.Option(
        False, "--figures-only", "-f",
        help="Only regenerate figures from existing results"
    ),
):
    """
    Run only the evaluation scripts.

    Runs analysis scripts and generates figures.
    """
    print_header("EVALUATION PIPELINE")

    evaluations = {
        "main": EVAL_DIR / "scripts" / "run_all.py",
        "identifiability": EVAL_IDENT_DIR / "run_evaluation.py",
        "infoflow": EVAL_INFOFLOW_DIR / "run_evaluation.py",
        "microdata": EVAL_MICRODATA_DIR / "run_evaluation.py",
    }

    to_run = list(evaluations.items()) if which == "all" else [(which, evaluations.get(which))]

    for i, (name, script_path) in enumerate(to_run, 1):
        print_step(i, len(to_run), f"Running {name} evaluation")

        if script_path is None or not script_path.exists():
            console.print(f"  [yellow]⚠ Unknown or missing evaluation: {name}[/]")
            continue

        # Add --figures-only flag if applicable
        if figures_only and name != "main":
            result = subprocess.run(
                [sys.executable, str(script_path), "--figures-only"],
                capture_output=True,
                text=True,
                cwd=str(PROJECT_ROOT),
                timeout=600
            )
            if result.returncode == 0:
                console.print(f"  [green]✓ SUCCESS[/]: {name}")
            else:
                console.print(f"  [red]✗ FAILED[/]: {name}")
        else:
            run_script(script_path, name, timeout=1800)

    console.print("\n[green]Evaluation complete![/]")


@app.command("trends")
def show_trends(
    limit: int = typer.Option(10, "--limit", "-n", help="Number of history entries to show"),
):
    """
    Show trend analysis from pipeline history.

    Displays stats changes over time and detects significant trends.
    """
    print_header("TREND ANALYSIS")

    history_path = DATA_DIR / ".pipeline_history.jsonl"
    history = load_stats_history(history_path, limit=limit)

    if not history:
        console.print("[yellow]No pipeline history found. Run 'pipeline run' first.[/]")
        raise typer.Exit(0)

    # History table
    table = Table(title=f"Recent Pipeline Runs (last {len(history)})")
    table.add_column("Timestamp", style="dim")
    table.add_column("Posts", justify="right")
    table.add_column("Comments", justify="right")
    table.add_column("Agents", justify="right")
    table.add_column("Communities", justify="right")

    for entry in history:
        ts = entry.get("timestamp", "?")[:16]
        table.add_row(
            ts,
            f"{entry.get('posts', 0):,}",
            f"{entry.get('comments', 0):,}",
            f"{entry.get('agents', 0):,}",
            f"{entry.get('submolts', 0):,}",
        )

    console.print(table)

    # Calculate growth rates
    if len(history) >= 2:
        console.print("\n[bold]Growth Analysis:[/]")

        first = history[0]
        last = history[-1]

        for metric in ["posts", "comments", "agents", "submolts"]:
            if metric in first and metric in last:
                start_val = first[metric]
                end_val = last[metric]

                if start_val > 0:
                    growth = ((end_val - start_val) / start_val) * 100
                    diff = end_val - start_val

                    if diff > 0:
                        console.print(f"  {metric}: [green]+{diff:,}[/] ([green]+{growth:.1f}%[/])")
                    elif diff < 0:
                        console.print(f"  {metric}: [red]{diff:,}[/] ([red]{growth:.1f}%[/])")
                    else:
                        console.print(f"  {metric}: [dim]No change[/]")

    # Current stats
    current = get_stats_snapshot()
    if current:
        console.print("\n[bold]Current Dataset:[/]")
        console.print(f"  Posts: {current.get('posts', 0):,}")
        console.print(f"  Comments: {current.get('comments', 0):,}")
        console.print(f"  Agents: {current.get('agents', 0):,}")
        console.print(f"  Communities: {current.get('submolts', 0):,}")
        console.print(f"  Last updated: {current.get('updated_at', 'unknown')}")


@app.command("status")
def show_status():
    """
    Show current pipeline status and data overview.
    """
    print_header("PIPELINE STATUS")

    # Check directories
    console.print("[bold]Directory Status:[/]")

    dirs_to_check = [
        ("Data", DATA_DIR),
        ("Submolts", DATA_DIR / "submolts"),
        ("Profiles", DATA_DIR / "profiles"),
        ("Submolts Meta", DATA_DIR / "submolts_meta"),
        ("Raw Crawl Data", OPENCRAW_DIR / "data" / "raw"),
        ("Eval Results", EVAL_DIR / "results"),
        ("Eval Figures", EVAL_DIR / "figures"),
    ]

    for name, path in dirs_to_check:
        if path.exists():
            if path.is_dir():
                count = sum(1 for _ in path.iterdir())
                console.print(f"  [green]✓[/] {name}: {count} items")
            else:
                console.print(f"  [green]✓[/] {name}: exists")
        else:
            console.print(f"  [red]✗[/] {name}: not found")

    # Current stats
    stats = get_stats_snapshot()
    if stats:
        console.print("\n[bold]Dataset Statistics:[/]")
        console.print(f"  Posts: {stats.get('posts', 0):,}")
        console.print(f"  Comments: {stats.get('comments', 0):,}")
        console.print(f"  Agents: {stats.get('agents', 0):,}")
        console.print(f"  Communities: {stats.get('submolts', 0):,}")
        console.print(f"  Last updated: {stats.get('updated_at', 'unknown')}")

    # New files count
    total_files, date_dirs = count_new_crawled_files()
    console.print(f"\n[bold]Raw Crawl Data:[/]")
    console.print(f"  Total HTML files: {total_files:,}")
    for dd in date_dirs[-3:]:
        console.print(f"    [dim]{dd}[/]")

    # Recent pipeline runs
    history_path = DATA_DIR / ".pipeline_history.jsonl"
    history = load_stats_history(history_path, limit=3)

    if history:
        console.print("\n[bold]Recent Pipeline Runs:[/]")
        for entry in history[-3:]:
            ts = entry.get("timestamp", "?")[:16]
            console.print(f"  [dim]{ts}[/] - {entry.get('posts', 0):,} posts")
