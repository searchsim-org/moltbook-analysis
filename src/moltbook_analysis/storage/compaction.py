"""
File compaction utilities for storage optimization.

Compacts small Parquet/JSONL files into larger, more efficient files.
"""

import asyncio
import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import pyarrow as pa
import pyarrow.parquet as pq

from moltbook_analysis.utils.logging import get_logger

logger = get_logger(__name__)


class ParquetCompactor:
    """
    Compacts small Parquet files into larger, optimized files.

    Features:
    - Merges small files within the same partition
    - Deduplicates records by global_id
    - Optimizes row group sizes
    - Preserves partitioning structure
    """

    def __init__(
        self,
        target_file_size_mb: int = 256,
        min_row_group_size: int = 100_000,
        compression: str = "zstd",
        compression_level: int = 3,
    ) -> None:
        """
        Initialize the compactor.

        Args:
            target_file_size_mb: Target size for compacted files
            min_row_group_size: Minimum rows per row group
            compression: Compression codec
            compression_level: Compression level
        """
        self.target_file_size_bytes = target_file_size_mb * 1024 * 1024
        self.min_row_group_size = min_row_group_size
        self.compression = compression
        self.compression_level = compression_level

    async def compact_partition(
        self,
        partition_path: Path,
        output_path: Optional[Path] = None,
        deduplicate: bool = True,
    ) -> dict[str, Any]:
        """
        Compact all Parquet files in a partition.

        Args:
            partition_path: Path to partition directory
            output_path: Output path (defaults to same directory)
            deduplicate: Whether to deduplicate by global_id

        Returns:
            Compaction statistics
        """
        if output_path is None:
            output_path = partition_path

        # Find all Parquet files
        parquet_files = sorted(partition_path.glob("*.parquet"))
        if len(parquet_files) <= 1:
            logger.debug("Skipping compaction - 1 or fewer files", path=str(partition_path))
            return {"status": "skipped", "reason": "insufficient_files"}

        logger.info(
            "Starting partition compaction",
            path=str(partition_path),
            files=len(parquet_files),
        )

        try:
            # Read all files into a single table
            tables = []
            total_rows = 0
            original_size = 0

            for pf in parquet_files:
                table = pq.read_table(pf)
                tables.append(table)
                total_rows += table.num_rows
                original_size += pf.stat().st_size

            # Concatenate all tables
            combined = pa.concat_tables(tables)

            # Deduplicate if requested
            if deduplicate and "global_id" in combined.column_names:
                combined = self._deduplicate_table(combined)
                deduped_rows = combined.num_rows
            else:
                deduped_rows = total_rows

            # Create output directory
            output_path.mkdir(parents=True, exist_ok=True)

            # Write compacted file(s)
            compacted_files = await self._write_compacted(combined, output_path)

            # Calculate new size
            new_size = sum(f.stat().st_size for f in compacted_files)

            # Remove original files if writing to same location
            if output_path == partition_path:
                for pf in parquet_files:
                    if pf not in compacted_files:
                        pf.unlink()

            stats = {
                "status": "success",
                "original_files": len(parquet_files),
                "compacted_files": len(compacted_files),
                "original_rows": total_rows,
                "final_rows": deduped_rows,
                "duplicates_removed": total_rows - deduped_rows,
                "original_size_mb": original_size / (1024 * 1024),
                "new_size_mb": new_size / (1024 * 1024),
                "compression_ratio": original_size / new_size if new_size > 0 else 0,
            }

            logger.info("Partition compaction complete", **stats)
            return stats

        except Exception as e:
            logger.error("Compaction failed", path=str(partition_path), error=str(e))
            return {"status": "error", "error": str(e)}

    def _deduplicate_table(self, table: pa.Table) -> pa.Table:
        """Deduplicate table by global_id, keeping last occurrence."""
        # Convert to pandas for deduplication (more efficient for this operation)
        df = table.to_pandas()
        df = df.drop_duplicates(subset=["global_id"], keep="last")
        return pa.Table.from_pandas(df, preserve_index=False)

    async def _write_compacted(
        self,
        table: pa.Table,
        output_path: Path,
    ) -> list[Path]:
        """Write compacted table, splitting if necessary."""
        written_files = []

        # Estimate rows per file based on target size
        # Rough estimate: assume 1KB per row on average
        estimated_row_size = 1024
        rows_per_file = self.target_file_size_bytes // estimated_row_size

        if table.num_rows <= rows_per_file:
            # Write single file
            file_path = output_path / "compacted_0000.parquet"
            pq.write_table(
                table,
                file_path,
                compression=self.compression,
                compression_level=self.compression_level,
                row_group_size=min(table.num_rows, self.min_row_group_size),
            )
            written_files.append(file_path)
        else:
            # Split into multiple files
            start_idx = 0
            file_num = 0

            while start_idx < table.num_rows:
                end_idx = min(start_idx + rows_per_file, table.num_rows)
                chunk = table.slice(start_idx, end_idx - start_idx)

                file_path = output_path / f"compacted_{file_num:04d}.parquet"
                pq.write_table(
                    chunk,
                    file_path,
                    compression=self.compression,
                    compression_level=self.compression_level,
                    row_group_size=min(chunk.num_rows, self.min_row_group_size),
                )
                written_files.append(file_path)

                start_idx = end_idx
                file_num += 1

        return written_files

    async def compact_all(
        self,
        base_path: Path,
        min_files_per_partition: int = 5,
    ) -> dict[str, Any]:
        """
        Compact all partitions under base path.

        Args:
            base_path: Base directory containing partitions
            min_files_per_partition: Minimum files to trigger compaction

        Returns:
            Overall compaction statistics
        """
        results = {
            "partitions_processed": 0,
            "partitions_compacted": 0,
            "partitions_skipped": 0,
            "total_original_files": 0,
            "total_compacted_files": 0,
            "total_duplicates_removed": 0,
        }

        # Find all partition directories
        for date_dir in base_path.glob("dt=*"):
            if not date_dir.is_dir():
                continue

            for type_dir in date_dir.glob("type=*"):
                if not type_dir.is_dir():
                    continue

                parquet_files = list(type_dir.glob("*.parquet"))
                results["partitions_processed"] += 1

                if len(parquet_files) < min_files_per_partition:
                    results["partitions_skipped"] += 1
                    continue

                stats = await self.compact_partition(type_dir)
                if stats.get("status") == "success":
                    results["partitions_compacted"] += 1
                    results["total_original_files"] += stats.get("original_files", 0)
                    results["total_compacted_files"] += stats.get("compacted_files", 0)
                    results["total_duplicates_removed"] += stats.get("duplicates_removed", 0)
                else:
                    results["partitions_skipped"] += 1

        logger.info("Full compaction complete", **results)
        return results


class JSONLCompactor:
    """
    Compacts JSONL files with deduplication and compression.
    """

    def __init__(
        self,
        target_file_size_mb: int = 100,
        compression: Optional[str] = "zstd",
    ) -> None:
        """
        Initialize the JSONL compactor.

        Args:
            target_file_size_mb: Target size for compacted files
            compression: Compression type (None, "zstd", "gzip")
        """
        self.target_file_size_bytes = target_file_size_mb * 1024 * 1024
        self.compression = compression

    async def compact_directory(
        self,
        input_path: Path,
        output_path: Optional[Path] = None,
        deduplicate_key: Optional[str] = "global_id",
    ) -> dict[str, Any]:
        """
        Compact JSONL files in a directory.

        Args:
            input_path: Input directory
            output_path: Output directory (defaults to input_path)
            deduplicate_key: Key to use for deduplication

        Returns:
            Compaction statistics
        """
        if output_path is None:
            output_path = input_path

        # Find all JSONL files
        patterns = ["*.jsonl", "*.jsonl.gz", "*.jsonl.zst"]
        jsonl_files = []
        for pattern in patterns:
            jsonl_files.extend(input_path.glob(pattern))

        if len(jsonl_files) <= 1:
            return {"status": "skipped", "reason": "insufficient_files"}

        logger.info(
            "Starting JSONL compaction",
            path=str(input_path),
            files=len(jsonl_files),
        )

        try:
            # Read all records
            all_records = []
            seen_ids = set()
            duplicates = 0

            for jf in sorted(jsonl_files):
                records = self._read_jsonl(jf)
                for record in records:
                    if deduplicate_key:
                        record_id = record.get(deduplicate_key)
                        if record_id in seen_ids:
                            duplicates += 1
                            continue
                        seen_ids.add(record_id)
                    all_records.append(record)

            # Write compacted file
            output_path.mkdir(parents=True, exist_ok=True)
            compacted_file = await self._write_compacted(all_records, output_path)

            # Remove original files if same location
            if output_path == input_path:
                for jf in jsonl_files:
                    if jf != compacted_file:
                        jf.unlink()

            return {
                "status": "success",
                "original_files": len(jsonl_files),
                "compacted_files": 1,
                "original_records": len(all_records) + duplicates,
                "final_records": len(all_records),
                "duplicates_removed": duplicates,
            }

        except Exception as e:
            logger.error("JSONL compaction failed", error=str(e))
            return {"status": "error", "error": str(e)}

    def _read_jsonl(self, file_path: Path) -> list[dict]:
        """Read records from a JSONL file (compressed or not)."""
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
            with gzip.open(file_path, "rt", encoding="utf-8") as f:
                for line in f:
                    if line.strip():
                        records.append(json.loads(line))
        else:
            with open(file_path, "r", encoding="utf-8") as f:
                for line in f:
                    if line.strip():
                        records.append(json.loads(line))

        return records

    async def _write_compacted(
        self,
        records: list[dict],
        output_path: Path,
    ) -> Path:
        """Write compacted records to file."""
        ext = ".jsonl"
        if self.compression == "zstd":
            ext = ".jsonl.zst"
        elif self.compression == "gzip":
            ext = ".jsonl.gz"

        file_path = output_path / f"compacted{ext}"

        if self.compression == "zstd":
            import zstandard as zstd
            cctx = zstd.ZstdCompressor(level=3)
            with open(file_path, "wb") as f:
                with cctx.stream_writer(f) as writer:
                    for record in records:
                        line = json.dumps(record) + "\n"
                        writer.write(line.encode("utf-8"))
        elif self.compression == "gzip":
            import gzip
            with gzip.open(file_path, "wt", encoding="utf-8") as f:
                for record in records:
                    f.write(json.dumps(record) + "\n")
        else:
            with open(file_path, "w", encoding="utf-8") as f:
                for record in records:
                    f.write(json.dumps(record) + "\n")

        return file_path


class StorageOptimizer:
    """
    High-level storage optimizer that combines Parquet and JSONL compaction.
    """

    def __init__(
        self,
        parquet_compactor: Optional[ParquetCompactor] = None,
        jsonl_compactor: Optional[JSONLCompactor] = None,
    ) -> None:
        """
        Initialize the optimizer.

        Args:
            parquet_compactor: Parquet compactor instance
            jsonl_compactor: JSONL compactor instance
        """
        self.parquet_compactor = parquet_compactor or ParquetCompactor()
        self.jsonl_compactor = jsonl_compactor or JSONLCompactor()

    async def optimize_storage(
        self,
        data_path: Path,
    ) -> dict[str, Any]:
        """
        Optimize all storage under data path.

        Args:
            data_path: Root data directory

        Returns:
            Optimization statistics
        """
        results = {
            "parquet": {},
            "jsonl": {},
            "raw": {},
        }

        # Compact Parquet files
        parquet_path = data_path / "parquet"
        if parquet_path.exists():
            results["parquet"] = await self.parquet_compactor.compact_all(parquet_path)

        # Compact metadata JSONL files
        metadata_path = data_path / "metadata"
        if metadata_path.exists():
            results["jsonl"] = await self.jsonl_compactor.compact_directory(metadata_path)

        # Compact raw response files
        raw_path = data_path / "raw"
        if raw_path.exists():
            for date_dir in raw_path.glob("dt=*"):
                if date_dir.is_dir():
                    await self.jsonl_compactor.compact_directory(date_dir)

        logger.info("Storage optimization complete", **results)
        return results

    async def calculate_storage_stats(
        self,
        data_path: Path,
    ) -> dict[str, Any]:
        """
        Calculate storage statistics.

        Args:
            data_path: Root data directory

        Returns:
            Storage statistics
        """
        stats = {
            "total_size_mb": 0,
            "parquet_size_mb": 0,
            "jsonl_size_mb": 0,
            "raw_size_mb": 0,
            "parquet_files": 0,
            "jsonl_files": 0,
            "raw_files": 0,
        }

        def get_dir_stats(path: Path, file_patterns: list[str]) -> tuple[int, int]:
            """Get size and count for files matching patterns."""
            total_size = 0
            count = 0
            for pattern in file_patterns:
                for f in path.rglob(pattern):
                    total_size += f.stat().st_size
                    count += 1
            return total_size, count

        # Parquet stats
        parquet_path = data_path / "parquet"
        if parquet_path.exists():
            size, count = get_dir_stats(parquet_path, ["*.parquet"])
            stats["parquet_size_mb"] = size / (1024 * 1024)
            stats["parquet_files"] = count

        # JSONL stats
        metadata_path = data_path / "metadata"
        if metadata_path.exists():
            size, count = get_dir_stats(
                metadata_path, ["*.jsonl", "*.jsonl.gz", "*.jsonl.zst"]
            )
            stats["jsonl_size_mb"] = size / (1024 * 1024)
            stats["jsonl_files"] = count

        # Raw stats
        raw_path = data_path / "raw"
        if raw_path.exists():
            size, count = get_dir_stats(
                raw_path, ["*.jsonl", "*.jsonl.gz", "*.jsonl.zst"]
            )
            stats["raw_size_mb"] = size / (1024 * 1024)
            stats["raw_files"] = count

        stats["total_size_mb"] = (
            stats["parquet_size_mb"]
            + stats["jsonl_size_mb"]
            + stats["raw_size_mb"]
        )

        return stats
