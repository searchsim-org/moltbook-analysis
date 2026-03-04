"""
CLI commands for anonymization operations.

Provides run, verify, and report commands for PII handling.
"""

import asyncio
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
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
    name="anonymize",
    help="Anonymization pipeline commands",
    no_args_is_help=True,
)


@app.command("run")
def run(
    input_path: Path = typer.Argument(
        ...,
        help="Input directory containing data to anonymize",
    ),
    output_path: Path = typer.Argument(
        ...,
        help="Output directory for anonymized data",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run", "-n",
        help="Show what would be anonymized without writing",
    ),
    rules: Optional[Path] = typer.Option(
        None,
        "--rules", "-r",
        help="Custom anonymization rules file",
    ),
    hash_secret: Optional[str] = typer.Option(
        None,
        "--hash-secret",
        envvar="MOLTBOOK_ANALYSIS_HASH_SECRET",
        help="Secret key for consistent hashing",
    ),
    parallel: int = typer.Option(
        4,
        "--parallel", "-j",
        help="Number of parallel workers",
    ),
) -> None:
    """Run the anonymization pipeline."""
    try:
        asyncio.run(_run_anonymization(
            input_path=input_path,
            output_path=output_path,
            dry_run=dry_run,
            rules=rules,
            hash_secret=hash_secret,
            parallel=parallel,
        ))
    except Exception as e:
        console.print(f"[red]Error: {e}[/red]")
        raise typer.Exit(1)


async def _run_anonymization(
    input_path: Path,
    output_path: Path,
    dry_run: bool,
    rules: Optional[Path],
    hash_secret: Optional[str],
    parallel: int,
) -> None:
    """Async implementation of run command."""
    from moltbook_analysis.anonymization.pipeline import AnonymizationPipeline
    from moltbook_analysis.anonymization.pii_detector import PIIDetector
    from moltbook_analysis.anonymization.redactor import Redactor
    from moltbook_analysis.anonymization.rules import RuleSet, load_rules_from_config

    if not input_path.exists():
        console.print(f"[red]Input path not found: {input_path}[/red]")
        raise typer.Exit(1)

    console.print(Panel.fit(
        "[bold blue]Anonymization Pipeline[/bold blue]\n"
        f"Input: {input_path}\n"
        f"Output: {output_path}\n"
        f"Dry run: {dry_run}",
        title="Configuration",
    ))

    # Load custom rules if provided
    rule_set = None
    if rules:
        import yaml
        with open(rules) as f:
            config = yaml.safe_load(f)
        rule_set = load_rules_from_config(config)
        console.print(f"[green]Loaded {len(rule_set._rules)} custom rules[/green]")

    # Initialize components
    detector = PIIDetector()
    redactor = Redactor(hash_secret=hash_secret)
    pipeline = AnonymizationPipeline(
        detector=detector,
        redactor=redactor,
        rule_set=rule_set,
    )

    if not dry_run:
        output_path.mkdir(parents=True, exist_ok=True)

    # Find files to process
    parquet_files = list(input_path.rglob("*.parquet"))
    jsonl_files = list(input_path.rglob("*.jsonl*"))
    total_files = len(parquet_files) + len(jsonl_files)

    if total_files == 0:
        console.print("[yellow]No files found to anonymize[/yellow]")
        return

    console.print(f"Found {len(parquet_files)} Parquet and {len(jsonl_files)} JSONL files")

    # Process with progress bar
    stats = {
        "files_processed": 0,
        "records_processed": 0,
        "pii_found": 0,
        "pii_redacted": 0,
    }

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        TimeElapsedColumn(),
        console=console,
    ) as progress:
        task = progress.add_task("Anonymizing...", total=total_files)

        # Process Parquet files
        for pf in parquet_files:
            result = await _anonymize_parquet(
                pipeline, pf, output_path, input_path, dry_run
            )
            stats["files_processed"] += 1
            stats["records_processed"] += result.get("records", 0)
            stats["pii_found"] += result.get("pii_found", 0)
            stats["pii_redacted"] += result.get("pii_redacted", 0)
            progress.advance(task)

        # Process JSONL files
        for jf in jsonl_files:
            result = await _anonymize_jsonl(
                pipeline, jf, output_path, input_path, dry_run
            )
            stats["files_processed"] += 1
            stats["records_processed"] += result.get("records", 0)
            stats["pii_found"] += result.get("pii_found", 0)
            stats["pii_redacted"] += result.get("pii_redacted", 0)
            progress.advance(task)

    # Print results
    _print_anonymization_stats(stats, dry_run)


async def _anonymize_parquet(
    pipeline,
    input_file: Path,
    output_base: Path,
    input_base: Path,
    dry_run: bool,
) -> dict:
    """Anonymize a single Parquet file."""
    import pyarrow.parquet as pq

    try:
        table = pq.read_table(input_file)
        records = table.to_pylist()

        pii_found = 0
        pii_redacted = 0

        # Process each record
        for record in records:
            result = await pipeline.anonymize_record(record)
            pii_found += result.get("pii_count", 0)
            pii_redacted += result.get("redactions", 0)

        if not dry_run:
            # Write anonymized file
            rel_path = input_file.relative_to(input_base)
            output_file = output_base / rel_path
            output_file.parent.mkdir(parents=True, exist_ok=True)

            import pyarrow as pa
            new_table = pa.Table.from_pylist(records)
            pq.write_table(new_table, output_file)

        return {
            "records": len(records),
            "pii_found": pii_found,
            "pii_redacted": pii_redacted,
        }

    except Exception as e:
        logger.error(f"Failed to anonymize {input_file}", error=str(e))
        return {"records": 0, "pii_found": 0, "pii_redacted": 0}


async def _anonymize_jsonl(
    pipeline,
    input_file: Path,
    output_base: Path,
    input_base: Path,
    dry_run: bool,
) -> dict:
    """Anonymize a single JSONL file."""
    import json

    try:
        # Read records
        records = []
        file_str = str(input_file)

        if file_str.endswith(".zst"):
            import zstandard as zstd
            with open(input_file, "rb") as f:
                dctx = zstd.ZstdDecompressor()
                with dctx.stream_reader(f) as reader:
                    text = reader.read().decode("utf-8")
                    for line in text.strip().split("\n"):
                        if line:
                            records.append(json.loads(line))
        elif file_str.endswith(".gz"):
            import gzip
            with gzip.open(input_file, "rt") as f:
                for line in f:
                    if line.strip():
                        records.append(json.loads(line))
        else:
            with open(input_file) as f:
                for line in f:
                    if line.strip():
                        records.append(json.loads(line))

        pii_found = 0
        pii_redacted = 0

        # Process each record
        for record in records:
            result = await pipeline.anonymize_record(record)
            pii_found += result.get("pii_count", 0)
            pii_redacted += result.get("redactions", 0)

        if not dry_run:
            # Write anonymized file
            rel_path = input_file.relative_to(input_base)
            output_file = output_base / rel_path
            output_file.parent.mkdir(parents=True, exist_ok=True)

            # Write with same compression
            if file_str.endswith(".zst"):
                import zstandard as zstd
                cctx = zstd.ZstdCompressor()
                with open(output_file, "wb") as f:
                    with cctx.stream_writer(f) as writer:
                        for record in records:
                            line = json.dumps(record) + "\n"
                            writer.write(line.encode("utf-8"))
            elif file_str.endswith(".gz"):
                import gzip
                with gzip.open(output_file, "wt") as f:
                    for record in records:
                        f.write(json.dumps(record) + "\n")
            else:
                with open(output_file, "w") as f:
                    for record in records:
                        f.write(json.dumps(record) + "\n")

        return {
            "records": len(records),
            "pii_found": pii_found,
            "pii_redacted": pii_redacted,
        }

    except Exception as e:
        logger.error(f"Failed to anonymize {input_file}", error=str(e))
        return {"records": 0, "pii_found": 0, "pii_redacted": 0}


@app.command("verify")
def verify(
    data_path: Path = typer.Argument(
        ...,
        help="Directory containing anonymized data to verify",
    ),
    report_file: Optional[Path] = typer.Option(
        None,
        "--report", "-r",
        help="Output report file (JSON)",
    ),
    fail_on_pii: bool = typer.Option(
        True,
        "--fail-on-pii/--no-fail",
        help="Exit with error if PII is found",
    ),
) -> None:
    """Verify that anonymized data contains no PII."""
    try:
        asyncio.run(_verify_anonymization(data_path, report_file, fail_on_pii))
    except Exception as e:
        console.print(f"[red]Error: {e}[/red]")
        raise typer.Exit(1)


async def _verify_anonymization(
    data_path: Path,
    report_file: Optional[Path],
    fail_on_pii: bool,
) -> None:
    """Async implementation of verify command."""
    from moltbook_analysis.anonymization.pii_detector import PIIDetector

    if not data_path.exists():
        console.print(f"[red]Data path not found: {data_path}[/red]")
        raise typer.Exit(1)

    console.print(Panel.fit(
        "[bold blue]PII Verification[/bold blue]\n"
        f"Path: {data_path}",
        title="Verification",
    ))

    detector = PIIDetector()

    findings = []
    files_scanned = 0
    records_scanned = 0

    # Find all data files
    parquet_files = list(data_path.rglob("*.parquet"))
    jsonl_files = list(data_path.rglob("*.jsonl*"))

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        console=console,
    ) as progress:
        total = len(parquet_files) + len(jsonl_files)
        task = progress.add_task("Scanning...", total=total)

        # Scan Parquet files
        for pf in parquet_files:
            import pyarrow.parquet as pq
            try:
                table = pq.read_table(pf)
                for record in table.to_pylist():
                    records_scanned += 1
                    file_findings = _scan_record_for_pii(
                        detector, record, str(pf), records_scanned
                    )
                    findings.extend(file_findings)
                files_scanned += 1
            except Exception as e:
                logger.warning(f"Failed to scan {pf}: {e}")
            progress.advance(task)

        # Scan JSONL files
        for jf in jsonl_files:
            import json
            try:
                records = _read_jsonl_file(jf)
                for record in records:
                    records_scanned += 1
                    file_findings = _scan_record_for_pii(
                        detector, record, str(jf), records_scanned
                    )
                    findings.extend(file_findings)
                files_scanned += 1
            except Exception as e:
                logger.warning(f"Failed to scan {jf}: {e}")
            progress.advance(task)

    # Generate report
    report = {
        "files_scanned": files_scanned,
        "records_scanned": records_scanned,
        "pii_findings": len(findings),
        "findings": findings[:100],  # Limit detailed findings
    }

    if report_file:
        import json
        with open(report_file, "w") as f:
            json.dump(report, f, indent=2)
        console.print(f"[green]Report saved to {report_file}[/green]")

    # Print summary
    table = Table(title="Verification Results")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", style="green")

    table.add_row("Files scanned", str(files_scanned))
    table.add_row("Records scanned", str(records_scanned))
    table.add_row("PII findings", str(len(findings)))

    console.print(table)

    if findings:
        console.print("\n[red]WARNING: PII detected in anonymized data![/red]")

        # Show sample findings
        sample_table = Table(title="Sample Findings (first 10)")
        sample_table.add_column("File")
        sample_table.add_column("Type")
        sample_table.add_column("Text")

        for finding in findings[:10]:
            sample_table.add_row(
                finding["file"][:30] + "...",
                finding["type"],
                finding["text"][:30] + "..." if len(finding["text"]) > 30 else finding["text"],
            )

        console.print(sample_table)

        if fail_on_pii:
            raise typer.Exit(1)
    else:
        console.print("\n[green]No PII detected - verification passed![/green]")


def _scan_record_for_pii(
    detector,
    record: dict,
    file_path: str,
    record_num: int,
) -> list[dict]:
    """Scan a record for PII."""
    findings = []

    def scan_value(value, path: str):
        if isinstance(value, str):
            entities = detector.detect(value)
            for entity in entities:
                findings.append({
                    "file": file_path,
                    "record": record_num,
                    "path": path,
                    "type": entity.entity_type.value,
                    "text": entity.text,
                    "score": entity.score,
                })
        elif isinstance(value, dict):
            for k, v in value.items():
                scan_value(v, f"{path}.{k}")
        elif isinstance(value, list):
            for i, v in enumerate(value):
                scan_value(v, f"{path}[{i}]")

    for key, value in record.items():
        scan_value(value, key)

    return findings


def _read_jsonl_file(file_path: Path) -> list[dict]:
    """Read JSONL file with compression support."""
    import json

    records = []
    file_str = str(file_path)

    if file_str.endswith(".zst"):
        import zstandard as zstd
        with open(file_path, "rb") as f:
            dctx = zstd.ZstdDecompressor()
            with dctx.stream_reader(f) as reader:
                text = reader.read().decode("utf-8")
                for line in text.strip().split("\n"):
                    if line:
                        records.append(json.loads(line))
    elif file_str.endswith(".gz"):
        import gzip
        with gzip.open(file_path, "rt") as f:
            for line in f:
                if line.strip():
                    records.append(json.loads(line))
    else:
        with open(file_path) as f:
            for line in f:
                if line.strip():
                    records.append(json.loads(line))

    return records


@app.command("report")
def report(
    data_path: Path = typer.Argument(
        ...,
        help="Directory containing data to analyze",
    ),
    output: Optional[Path] = typer.Option(
        None,
        "--output", "-o",
        help="Output file for detailed report",
    ),
) -> None:
    """Generate anonymization report."""
    asyncio.run(_generate_report(data_path, output))


async def _generate_report(data_path: Path, output: Optional[Path]) -> None:
    """Generate detailed anonymization report."""
    from moltbook_analysis.anonymization.pii_detector import PIIDetector, PIIType

    detector = PIIDetector()

    # Count PII by type
    pii_counts = {t: 0 for t in PIIType}
    total_records = 0
    records_with_pii = 0

    parquet_files = list(data_path.rglob("*.parquet"))
    jsonl_files = list(data_path.rglob("*.jsonl*"))

    with Progress(console=console) as progress:
        task = progress.add_task("Analyzing...", total=len(parquet_files) + len(jsonl_files))

        for pf in parquet_files:
            import pyarrow.parquet as pq
            try:
                table = pq.read_table(pf)
                for record in table.to_pylist():
                    total_records += 1
                    has_pii = False
                    for key, value in record.items():
                        if isinstance(value, str):
                            entities = detector.detect(value)
                            for e in entities:
                                pii_counts[e.entity_type] += 1
                                has_pii = True
                    if has_pii:
                        records_with_pii += 1
            except Exception:
                pass
            progress.advance(task)

        for jf in jsonl_files:
            try:
                records = _read_jsonl_file(jf)
                for record in records:
                    total_records += 1
                    has_pii = False
                    for key, value in record.items():
                        if isinstance(value, str):
                            entities = detector.detect(value)
                            for e in entities:
                                pii_counts[e.entity_type] += 1
                                has_pii = True
                    if has_pii:
                        records_with_pii += 1
            except Exception:
                pass
            progress.advance(task)

    # Print report
    table = Table(title="PII Analysis Report")
    table.add_column("PII Type", style="cyan")
    table.add_column("Count", style="green")

    for pii_type, count in sorted(pii_counts.items(), key=lambda x: -x[1]):
        if count > 0:
            table.add_row(pii_type.value, str(count))

    console.print(table)

    summary = Table(title="Summary")
    summary.add_column("Metric", style="cyan")
    summary.add_column("Value", style="green")
    summary.add_row("Total records", str(total_records))
    summary.add_row("Records with PII", str(records_with_pii))
    summary.add_row("PII rate", f"{100 * records_with_pii / max(total_records, 1):.1f}%")
    summary.add_row("Total PII instances", str(sum(pii_counts.values())))

    console.print(summary)

    if output:
        import json
        report_data = {
            "total_records": total_records,
            "records_with_pii": records_with_pii,
            "pii_counts": {k.value: v for k, v in pii_counts.items()},
        }
        with open(output, "w") as f:
            json.dump(report_data, f, indent=2)
        console.print(f"\n[green]Report saved to {output}[/green]")


def _print_anonymization_stats(stats: dict, dry_run: bool) -> None:
    """Print anonymization statistics."""
    table = Table(title="Anonymization Results" + (" (Dry Run)" if dry_run else ""))
    table.add_column("Metric", style="cyan")
    table.add_column("Value", style="green")

    table.add_row("Files processed", str(stats["files_processed"]))
    table.add_row("Records processed", str(stats["records_processed"]))
    table.add_row("PII found", str(stats["pii_found"]))
    table.add_row("PII redacted", str(stats["pii_redacted"]))

    console.print(table)
