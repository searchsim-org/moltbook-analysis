"""
Batched Parquet writer with partitioning.

Writes crawled content to Parquet files with date/type partitioning.
"""

import asyncio
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import pyarrow as pa
import pyarrow.parquet as pq

from moltbook_analysis.utils.logging import get_logger

logger = get_logger(__name__)


class ParquetWriter:
    """
    Batched Parquet writer with automatic partitioning.

    Features:
    - Date-based partitioning (dt=YYYY-MM-DD)
    - Type-based sub-partitioning (type=content_item, etc.)
    - Automatic batching and flushing
    - Zstd compression
    - Row group size optimization
    """

    # Schema for content items
    CONTENT_SCHEMA = pa.schema([
        ("global_id", pa.string()),
        ("source_id", pa.string()),
        ("source_kind", pa.string()),
        ("title", pa.string()),
        ("text", pa.string()),
        ("content_hash", pa.string()),
        ("author_source_id", pa.string()),
        ("community_source_id", pa.string()),
        ("thread_root_source_id", pa.string()),
        ("parent_source_id", pa.string()),
        ("canonical_url", pa.string()),
        ("created_at", pa.timestamp("us", tz="UTC")),
        ("edited_at", pa.timestamp("us", tz="UTC")),
        ("score", pa.int64()),
        ("comment_count", pa.int64()),
        ("crawled_at", pa.timestamp("us", tz="UTC")),
        ("access_tier", pa.string()),
        ("is_deleted", pa.bool_()),
    ])

    # Schema for crawl observations
    OBSERVATION_SCHEMA = pa.schema([
        ("global_id", pa.string()),
        ("job_id", pa.string()),
        ("request_url", pa.string()),
        ("final_url", pa.string()),
        ("http_status", pa.int32()),
        ("content_type", pa.string()),
        ("content_length", pa.int64()),
        ("fetch_time_ms", pa.float64()),
        ("observed_at", pa.timestamp("us", tz="UTC")),
        ("robots_checked", pa.bool_()),
        ("rate_limited", pa.bool_()),
        ("error_message", pa.string()),
    ])

    # Schema for actors
    ACTOR_SCHEMA = pa.schema([
        ("global_id", pa.string()),
        ("source_id", pa.string()),
        ("handle_hash", pa.string()),
        ("display_name_hash", pa.string()),
        ("actor_type", pa.string()),
        ("first_seen_at", pa.timestamp("us", tz="UTC")),
        ("access_tier", pa.string()),
    ])

    # Schema for edges
    EDGE_SCHEMA = pa.schema([
        ("global_id", pa.string()),
        ("edge_type", pa.string()),
        ("child_source_id", pa.string()),
        ("parent_source_id", pa.string()),
        ("thread_root_source_id", pa.string()),
        ("community_source_id", pa.string()),
        ("valid_from", pa.timestamp("us", tz="UTC")),
    ])

    def __init__(
        self,
        base_path: Path,
        batch_size: int = 1000,
        compression: str = "zstd",
        compression_level: int = 3,
    ) -> None:
        """
        Initialize the Parquet writer.

        Args:
            base_path: Base directory for Parquet files
            batch_size: Number of records to batch before writing
            compression: Compression codec (zstd, snappy, gzip)
            compression_level: Compression level (1-22 for zstd)
        """
        self.base_path = Path(base_path)
        self.batch_size = batch_size
        self.compression = compression
        self.compression_level = compression_level

        # Buffers for each record type
        self._buffers: dict[str, list[dict]] = {
            "content_item": [],
            "observation": [],
            "actor": [],
            "edge": [],
        }

        # File counters per partition
        self._file_counters: dict[str, int] = {}

        # Lock for thread safety
        self._lock = asyncio.Lock()

        # Statistics
        self._records_written: dict[str, int] = {
            "content_item": 0,
            "observation": 0,
            "actor": 0,
            "edge": 0,
        }

        logger.info(
            "ParquetWriter initialized",
            base_path=str(base_path),
            batch_size=batch_size,
            compression=compression,
        )

    async def write_content_item(self, item: dict[str, Any]) -> None:
        """Write a content item (post or comment)."""
        await self._add_to_buffer("content_item", item)

    async def write_observation(self, observation: dict[str, Any]) -> None:
        """Write a crawl observation."""
        await self._add_to_buffer("observation", observation)

    async def write_actor(self, actor: dict[str, Any]) -> None:
        """Write an actor record."""
        await self._add_to_buffer("actor", actor)

    async def write_edge(self, edge: dict[str, Any]) -> None:
        """Write an edge record."""
        await self._add_to_buffer("edge", edge)

    async def write_batch(
        self,
        record_type: str,
        records: list[dict[str, Any]],
    ) -> None:
        """Write a batch of records directly."""
        async with self._lock:
            self._buffers[record_type].extend(records)
            if len(self._buffers[record_type]) >= self.batch_size:
                await self._flush_buffer(record_type)

    async def _add_to_buffer(self, record_type: str, record: dict) -> None:
        """Add a record to the buffer and flush if needed."""
        async with self._lock:
            self._buffers[record_type].append(record)
            if len(self._buffers[record_type]) >= self.batch_size:
                await self._flush_buffer(record_type)

    async def _flush_buffer(self, record_type: str) -> None:
        """Flush buffer to disk."""
        records = self._buffers[record_type]
        if not records:
            return

        try:
            # Get schema for record type
            schema = self._get_schema(record_type)

            # Convert records to PyArrow table
            table = self._records_to_table(records, schema)

            # Determine partition path
            partition_date = datetime.utcnow().strftime("%Y-%m-%d")
            partition_path = self.base_path / f"dt={partition_date}" / f"type={record_type}"
            partition_path.mkdir(parents=True, exist_ok=True)

            # Get file counter for this partition
            partition_key = f"{partition_date}/{record_type}"
            if partition_key not in self._file_counters:
                # Find existing files to continue numbering
                existing = list(partition_path.glob("data_*.parquet"))
                self._file_counters[partition_key] = len(existing)

            # Write to file
            file_num = self._file_counters[partition_key]
            file_path = partition_path / f"data_{file_num:04d}.parquet"

            pq.write_table(
                table,
                file_path,
                compression=self.compression,
                compression_level=self.compression_level,
                row_group_size=min(len(records), 10000),
            )

            self._file_counters[partition_key] += 1
            self._records_written[record_type] += len(records)

            logger.debug(
                "Flushed Parquet buffer",
                record_type=record_type,
                records=len(records),
                file=str(file_path),
            )

            # Clear buffer
            self._buffers[record_type] = []

        except Exception as e:
            logger.error(
                "Failed to flush Parquet buffer",
                record_type=record_type,
                error=str(e),
            )
            raise

    def _get_schema(self, record_type: str) -> pa.Schema:
        """Get PyArrow schema for record type."""
        schemas = {
            "content_item": self.CONTENT_SCHEMA,
            "observation": self.OBSERVATION_SCHEMA,
            "actor": self.ACTOR_SCHEMA,
            "edge": self.EDGE_SCHEMA,
        }
        return schemas.get(record_type, self.CONTENT_SCHEMA)

    def _records_to_table(
        self,
        records: list[dict],
        schema: pa.Schema,
    ) -> pa.Table:
        """Convert records to PyArrow table with schema enforcement."""
        # Normalize records to match schema
        normalized = []
        for record in records:
            row = {}
            for field in schema:
                value = self._extract_nested_value(record, field.name)
                row[field.name] = self._convert_value(value, field.type)
            normalized.append(row)

        # Build arrays for each column
        arrays = []
        for field in schema:
            values = [row[field.name] for row in normalized]
            arrays.append(pa.array(values, type=field.type))

        return pa.Table.from_arrays(arrays, schema=schema)

    def _extract_nested_value(self, record: dict, field_name: str) -> Any:
        """Extract value from potentially nested record."""
        # Direct lookup
        if field_name in record:
            return record[field_name]

        # Try nested lookups for common patterns
        nested_paths = {
            "source_id": ["identity", "source_id"],
            "source_kind": ["identity", "source_kind"],
            "content_hash": ["content", "content_hash"],
            "thread_root_source_id": ["relations", "thread_root_source_id"],
            "parent_source_id": ["relations", "parent_source_id"],
            "canonical_url": ["identity", "canonical_url"],
            "access_tier": ["governance", "access_tier"],
            "is_deleted": ["governance", "content_status", "deleted"],
            "handle_hash": ["identity", "handle"],
            "actor_type": ["identity", "actor_type"],
            "edge_type": ["edge", "edge_type"],
            "child_source_id": ["edge", "child_source_id"],
        }

        if field_name in nested_paths:
            value = record
            for key in nested_paths[field_name]:
                if isinstance(value, dict) and key in value:
                    value = value[key]
                else:
                    return None
            return value

        # Try content fields
        if field_name in ("title", "text"):
            content = record.get("content", {})
            if isinstance(content, dict):
                return content.get(field_name)

        # Try valid_time fields
        if field_name in ("created_at", "edited_at"):
            valid_time = record.get("valid_time", {})
            if isinstance(valid_time, dict):
                return valid_time.get(field_name)

        # Try attribution fields
        if field_name == "author_source_id":
            attribution = record.get("attribution", {})
            if isinstance(attribution, dict):
                return attribution.get("actor_id") or attribution.get("author_source_id")

        if field_name == "community_source_id":
            # Try multiple paths
            attribution = record.get("attribution", {})
            if isinstance(attribution, dict) and "in_community_id" in attribution:
                return attribution["in_community_id"]
            edge = record.get("edge", {})
            if isinstance(edge, dict) and "community_source_id" in edge:
                return edge["community_source_id"]

        return None

    def _convert_value(self, value: Any, pa_type: pa.DataType) -> Any:
        """Convert Python value to PyArrow-compatible type."""
        if value is None:
            return None

        if pa.types.is_timestamp(pa_type):
            if isinstance(value, str):
                try:
                    return datetime.fromisoformat(value.replace("Z", "+00:00"))
                except ValueError:
                    return None
            elif isinstance(value, datetime):
                return value
            return None

        if pa.types.is_boolean(pa_type):
            return bool(value)

        if pa.types.is_integer(pa_type):
            try:
                return int(value)
            except (ValueError, TypeError):
                return None

        if pa.types.is_floating(pa_type):
            try:
                return float(value)
            except (ValueError, TypeError):
                return None

        if pa.types.is_string(pa_type):
            return str(value) if value is not None else None

        return value

    async def flush_all(self) -> None:
        """Flush all buffers to disk."""
        async with self._lock:
            for record_type in self._buffers:
                if self._buffers[record_type]:
                    await self._flush_buffer(record_type)

    async def close(self) -> None:
        """Close writer and flush remaining data."""
        await self.flush_all()
        logger.info(
            "ParquetWriter closed",
            records_written=self._records_written,
        )

    def get_statistics(self) -> dict[str, Any]:
        """Get writer statistics."""
        return {
            "records_written": self._records_written.copy(),
            "buffer_sizes": {k: len(v) for k, v in self._buffers.items()},
            "partitions": len(self._file_counters),
        }
