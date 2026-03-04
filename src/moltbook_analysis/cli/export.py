"""
CLI commands for data export operations.

Provides export functionality for various formats.
"""

import asyncio
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.progress import Progress, SpinnerColumn, TextColumn
from rich.table import Table

from moltbook_analysis.utils.logging import get_logger

logger = get_logger(__name__)
console = Console()

app = typer.Typer(
    name="export",
    help="Data export commands",
    no_args_is_help=True,
)


class ExportFormat:
    """Export format constants."""

    PARQUET = "parquet"
    CSV = "csv"
    JSONL = "jsonl"
    EDGELIST = "edgelist"
    GRAPHML = "graphml"
    NEO4J = "neo4j"


@app.command("parquet")
def export_parquet(
    input_path: Path = typer.Argument(
        ...,
        help="Input directory containing data",
    ),
    output_path: Path = typer.Argument(
        ...,
        help="Output Parquet file or directory",
    ),
    entity_type: Optional[str] = typer.Option(
        None,
        "--type", "-t",
        help="Filter by entity type (content_item, actor, edge, etc.)",
    ),
    date_from: Optional[str] = typer.Option(
        None,
        "--from",
        help="Start date (YYYY-MM-DD)",
    ),
    date_to: Optional[str] = typer.Option(
        None,
        "--to",
        help="End date (YYYY-MM-DD)",
    ),
    merge: bool = typer.Option(
        False,
        "--merge", "-m",
        help="Merge into single file",
    ),
) -> None:
    """Export data to Parquet format."""
    asyncio.run(_export_parquet(
        input_path, output_path, entity_type, date_from, date_to, merge
    ))


async def _export_parquet(
    input_path: Path,
    output_path: Path,
    entity_type: Optional[str],
    date_from: Optional[str],
    date_to: Optional[str],
    merge: bool,
) -> None:
    """Export to Parquet implementation."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    if not input_path.exists():
        console.print(f"[red]Input path not found: {input_path}[/red]")
        raise typer.Exit(1)

    # Find Parquet files
    parquet_files = list(input_path.rglob("*.parquet"))

    # Filter by entity type if specified
    if entity_type:
        parquet_files = [
            f for f in parquet_files
            if f"type={entity_type}" in str(f)
        ]

    # Filter by date range
    if date_from or date_to:
        filtered = []
        for f in parquet_files:
            # Extract date from path (dt=YYYY-MM-DD)
            path_str = str(f)
            if "dt=" in path_str:
                import re
                match = re.search(r"dt=(\d{4}-\d{2}-\d{2})", path_str)
                if match:
                    file_date = match.group(1)
                    if date_from and file_date < date_from:
                        continue
                    if date_to and file_date > date_to:
                        continue
            filtered.append(f)
        parquet_files = filtered

    if not parquet_files:
        console.print("[yellow]No matching files found[/yellow]")
        return

    console.print(f"Found {len(parquet_files)} Parquet files to export")

    with Progress(SpinnerColumn(), TextColumn("{task.description}"), console=console) as progress:
        task = progress.add_task("Exporting...", total=len(parquet_files))

        if merge:
            # Read all and merge
            tables = []
            for pf in parquet_files:
                tables.append(pq.read_table(pf))
                progress.advance(task)

            merged = pa.concat_tables(tables)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            pq.write_table(merged, output_path)
            console.print(f"[green]Exported {merged.num_rows} rows to {output_path}[/green]")
        else:
            # Copy files preserving structure
            output_path.mkdir(parents=True, exist_ok=True)
            for pf in parquet_files:
                rel_path = pf.relative_to(input_path)
                out_file = output_path / rel_path
                out_file.parent.mkdir(parents=True, exist_ok=True)

                import shutil
                shutil.copy2(pf, out_file)
                progress.advance(task)

            console.print(f"[green]Exported {len(parquet_files)} files to {output_path}[/green]")


@app.command("csv")
def export_csv(
    input_path: Path = typer.Argument(
        ...,
        help="Input directory containing data",
    ),
    output_path: Path = typer.Argument(
        ...,
        help="Output CSV file",
    ),
    entity_type: Optional[str] = typer.Option(
        None,
        "--type", "-t",
        help="Filter by entity type",
    ),
    columns: Optional[str] = typer.Option(
        None,
        "--columns", "-c",
        help="Comma-separated list of columns to include",
    ),
) -> None:
    """Export data to CSV format."""
    asyncio.run(_export_csv(input_path, output_path, entity_type, columns))


async def _export_csv(
    input_path: Path,
    output_path: Path,
    entity_type: Optional[str],
    columns: Optional[str],
) -> None:
    """Export to CSV implementation."""
    import pyarrow.parquet as pq

    parquet_files = list(input_path.rglob("*.parquet"))

    if entity_type:
        parquet_files = [f for f in parquet_files if f"type={entity_type}" in str(f)]

    if not parquet_files:
        console.print("[yellow]No matching files found[/yellow]")
        return

    # Read all files
    import pyarrow as pa
    tables = [pq.read_table(pf) for pf in parquet_files]
    merged = pa.concat_tables(tables)

    # Select columns if specified
    if columns:
        col_list = [c.strip() for c in columns.split(",")]
        merged = merged.select(col_list)

    # Convert to pandas and save as CSV
    df = merged.to_pandas()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(output_path, index=False)

    console.print(f"[green]Exported {len(df)} rows to {output_path}[/green]")


@app.command("jsonl")
def export_jsonl(
    input_path: Path = typer.Argument(
        ...,
        help="Input directory containing data",
    ),
    output_path: Path = typer.Argument(
        ...,
        help="Output JSONL file",
    ),
    entity_type: Optional[str] = typer.Option(
        None,
        "--type", "-t",
        help="Filter by entity type",
    ),
    compress: bool = typer.Option(
        False,
        "--compress", "-z",
        help="Compress output with zstd",
    ),
) -> None:
    """Export data to JSONL format."""
    asyncio.run(_export_jsonl(input_path, output_path, entity_type, compress))


async def _export_jsonl(
    input_path: Path,
    output_path: Path,
    entity_type: Optional[str],
    compress: bool,
) -> None:
    """Export to JSONL implementation."""
    import json
    import pyarrow.parquet as pq

    parquet_files = list(input_path.rglob("*.parquet"))

    if entity_type:
        parquet_files = [f for f in parquet_files if f"type={entity_type}" in str(f)]

    if not parquet_files:
        console.print("[yellow]No matching files found[/yellow]")
        return

    output_path.parent.mkdir(parents=True, exist_ok=True)
    records_written = 0

    if compress:
        import zstandard as zstd
        output_file = output_path.with_suffix(".jsonl.zst")
        cctx = zstd.ZstdCompressor()

        with open(output_file, "wb") as f:
            with cctx.stream_writer(f) as writer:
                for pf in parquet_files:
                    table = pq.read_table(pf)
                    for record in table.to_pylist():
                        line = json.dumps(record, default=str) + "\n"
                        writer.write(line.encode("utf-8"))
                        records_written += 1
    else:
        with open(output_path, "w") as f:
            for pf in parquet_files:
                table = pq.read_table(pf)
                for record in table.to_pylist():
                    f.write(json.dumps(record, default=str) + "\n")
                    records_written += 1

    console.print(f"[green]Exported {records_written} records to {output_path}[/green]")


@app.command("graph")
def export_graph(
    input_path: Path = typer.Argument(
        ...,
        help="Input directory containing data",
    ),
    output_path: Path = typer.Argument(
        ...,
        help="Output file",
    ),
    format: str = typer.Option(
        "edgelist",
        "--format", "-f",
        help="Graph format (edgelist, graphml, neo4j)",
    ),
    include_nodes: bool = typer.Option(
        True,
        "--include-nodes/--edges-only",
        help="Include node attributes",
    ),
) -> None:
    """Export graph data for network analysis."""
    asyncio.run(_export_graph(input_path, output_path, format, include_nodes))


async def _export_graph(
    input_path: Path,
    output_path: Path,
    format: str,
    include_nodes: bool,
) -> None:
    """Export graph implementation."""
    import pyarrow.parquet as pq

    # Find edge files
    edge_files = [f for f in input_path.rglob("*.parquet") if "type=edge" in str(f)]

    if not edge_files:
        console.print("[yellow]No edge files found[/yellow]")
        return

    # Read all edges
    edges = []
    for ef in edge_files:
        table = pq.read_table(ef)
        for record in table.to_pylist():
            edges.append(record)

    console.print(f"Found {len(edges)} edges")

    output_path.parent.mkdir(parents=True, exist_ok=True)

    if format == "edgelist":
        _export_edgelist(edges, output_path)
    elif format == "graphml":
        _export_graphml(edges, output_path, include_nodes)
    elif format == "neo4j":
        _export_neo4j(edges, output_path, include_nodes)
    else:
        console.print(f"[red]Unknown format: {format}[/red]")
        raise typer.Exit(1)


def _export_edgelist(edges: list[dict], output_path: Path) -> None:
    """Export edges as edgelist."""
    with open(output_path, "w") as f:
        # Header
        f.write("source,target,type,weight\n")

        for edge in edges:
            source = edge.get("child_source_id", "")
            target = edge.get("parent_source_id", "")
            edge_type = edge.get("edge_type", "")
            weight = 1

            if source and target:
                f.write(f"{source},{target},{edge_type},{weight}\n")

    console.print(f"[green]Exported edgelist to {output_path}[/green]")


def _export_graphml(edges: list[dict], output_path: Path, include_nodes: bool) -> None:
    """Export edges as GraphML."""
    import xml.etree.ElementTree as ET

    # Create GraphML structure
    graphml = ET.Element("graphml")
    graphml.set("xmlns", "http://graphml.graphdrawing.org/xmlns")

    # Define key attributes
    key_type = ET.SubElement(graphml, "key")
    key_type.set("id", "edge_type")
    key_type.set("for", "edge")
    key_type.set("attr.name", "edge_type")
    key_type.set("attr.type", "string")

    # Create graph
    graph = ET.SubElement(graphml, "graph")
    graph.set("id", "G")
    graph.set("edgedefault", "directed")

    # Collect unique nodes
    nodes = set()
    for edge in edges:
        if edge.get("child_source_id"):
            nodes.add(edge["child_source_id"])
        if edge.get("parent_source_id"):
            nodes.add(edge["parent_source_id"])

    # Add nodes
    for node_id in nodes:
        node = ET.SubElement(graph, "node")
        node.set("id", node_id)

    # Add edges
    for i, edge in enumerate(edges):
        source = edge.get("child_source_id", "")
        target = edge.get("parent_source_id", "")

        if source and target:
            edge_elem = ET.SubElement(graph, "edge")
            edge_elem.set("id", f"e{i}")
            edge_elem.set("source", source)
            edge_elem.set("target", target)

            data = ET.SubElement(edge_elem, "data")
            data.set("key", "edge_type")
            data.text = edge.get("edge_type", "")

    # Write to file
    tree = ET.ElementTree(graphml)
    tree.write(output_path, encoding="utf-8", xml_declaration=True)

    console.print(f"[green]Exported GraphML to {output_path}[/green]")


def _export_neo4j(edges: list[dict], output_path: Path, include_nodes: bool) -> None:
    """Export as Neo4j import CSV files."""
    # Create nodes file
    nodes_path = output_path.with_suffix(".nodes.csv")
    edges_path = output_path.with_suffix(".edges.csv")

    # Collect unique nodes
    nodes = {}
    for edge in edges:
        for key in ["child_source_id", "parent_source_id"]:
            node_id = edge.get(key)
            if node_id and node_id not in nodes:
                nodes[node_id] = {"id": node_id}

    # Write nodes
    with open(nodes_path, "w") as f:
        f.write(":ID,:LABEL\n")
        for node_id in nodes:
            f.write(f"{node_id},Node\n")

    # Write edges
    with open(edges_path, "w") as f:
        f.write(":START_ID,:END_ID,:TYPE\n")
        for edge in edges:
            source = edge.get("child_source_id", "")
            target = edge.get("parent_source_id", "")
            edge_type = edge.get("edge_type", "RELATES_TO").upper()

            if source and target:
                f.write(f"{source},{target},{edge_type}\n")

    console.print(f"[green]Exported Neo4j files:[/green]")
    console.print(f"  Nodes: {nodes_path}")
    console.print(f"  Edges: {edges_path}")


@app.command("sample")
def export_sample(
    input_path: Path = typer.Argument(
        ...,
        help="Input directory containing data",
    ),
    output_path: Path = typer.Argument(
        ...,
        help="Output directory for sample",
    ),
    n: int = typer.Option(
        1000,
        "--n", "-n",
        help="Number of records to sample",
    ),
    seed: int = typer.Option(
        42,
        "--seed",
        help="Random seed for reproducibility",
    ),
) -> None:
    """Export a random sample of data."""
    asyncio.run(_export_sample(input_path, output_path, n, seed))


async def _export_sample(
    input_path: Path,
    output_path: Path,
    n: int,
    seed: int,
) -> None:
    """Export sample implementation."""
    import random
    import pyarrow as pa
    import pyarrow.parquet as pq

    random.seed(seed)

    parquet_files = list(input_path.rglob("*.parquet"))

    if not parquet_files:
        console.print("[yellow]No Parquet files found[/yellow]")
        return

    # Read all records
    all_records = []
    for pf in parquet_files:
        table = pq.read_table(pf)
        all_records.extend(table.to_pylist())

    # Sample
    if len(all_records) <= n:
        sample = all_records
    else:
        sample = random.sample(all_records, n)

    # Write sample
    output_path.mkdir(parents=True, exist_ok=True)
    output_file = output_path / "sample.parquet"

    table = pa.Table.from_pylist(sample)
    pq.write_table(table, output_file)

    console.print(f"[green]Exported {len(sample)} records to {output_file}[/green]")


@app.command("query")
def export_query(
    input_path: Path = typer.Argument(
        ...,
        help="Input directory containing data",
    ),
    query: str = typer.Argument(
        ...,
        help="SQL query to execute (use 'data' as table name)",
    ),
    output_path: Optional[Path] = typer.Option(
        None,
        "--output", "-o",
        help="Output file (prints to console if not specified)",
    ),
    format: str = typer.Option(
        "table",
        "--format", "-f",
        help="Output format (table, csv, json)",
    ),
) -> None:
    """Execute SQL query on data and export results."""
    asyncio.run(_export_query(input_path, query, output_path, format))


async def _export_query(
    input_path: Path,
    query: str,
    output_path: Optional[Path],
    format: str,
) -> None:
    """Execute query and export."""
    try:
        import duckdb
    except ImportError:
        console.print("[red]DuckDB not installed. Install with: pip install duckdb[/red]")
        raise typer.Exit(1)

    # Find Parquet files
    parquet_pattern = str(input_path / "**" / "*.parquet")

    # Execute query
    conn = duckdb.connect()

    # Register Parquet files as 'data' table
    full_query = f"""
    CREATE VIEW data AS
    SELECT * FROM read_parquet('{parquet_pattern}');
    {query}
    """

    try:
        result = conn.execute(query.replace("data", f"read_parquet('{parquet_pattern}')"))
        df = result.fetchdf()
    except Exception as e:
        console.print(f"[red]Query error: {e}[/red]")
        raise typer.Exit(1)

    if output_path:
        if format == "csv":
            df.to_csv(output_path, index=False)
        elif format == "json":
            df.to_json(output_path, orient="records", indent=2)
        else:
            import pyarrow as pa
            import pyarrow.parquet as pq
            table = pa.Table.from_pandas(df)
            pq.write_table(table, output_path)

        console.print(f"[green]Exported {len(df)} rows to {output_path}[/green]")
    else:
        if format == "table":
            table = Table()
            for col in df.columns:
                table.add_column(col)
            for _, row in df.head(50).iterrows():
                table.add_row(*[str(v) for v in row])
            console.print(table)
            if len(df) > 50:
                console.print(f"[yellow]Showing 50 of {len(df)} rows[/yellow]")
        elif format == "csv":
            console.print(df.to_csv(index=False))
        else:
            console.print(df.to_json(orient="records", indent=2))
