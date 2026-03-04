"""
Storage management for Parquet and JSONL files.

Provides batched writing, partitioning, and file rotation.
"""

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from moltbook_analysis.config import StorageSettings
from moltbook_analysis.schema.base import BaseSchema
from moltbook_analysis.schema.crawl_observation import CrawlObservation
from moltbook_analysis.utils.logging import get_logger

logger = get_logger(__name__)


class StorageManager:
    """
    Manages storage of crawled data in Parquet and JSONL formats.

    Features:
    - Batched writing for efficiency
    - Date-based partitioning
    - Automatic file rotation
    - Multiple output formats
    """

    def __init__(self, settings: StorageSettings) -> None:
        """
        Initialize the storage manager.

        Args:
            settings: Storage configuration
        """
        self.settings = settings
        self._started = False

        # Batches for accumulating records
        self._observations_batch: list[dict] = []
        self._content_batch: list[dict] = []
        self._metadata_batch: list[dict] = []

        # File counters for rotation
        self._file_counters: dict[str, int] = {}

        # Lock for thread safety
        self._lock = asyncio.Lock()

        logger.info(
            "Storage manager initialized",
            base_path=str(settings.base_path),
            parquet_batch_size=settings.parquet_batch_size,
        )

    async def start(self) -> None:
        """Start the storage manager and create directories."""
        self.settings.base_path.mkdir(parents=True, exist_ok=True)
        self.settings.raw_path.mkdir(parents=True, exist_ok=True)
        self.settings.parquet_path.mkdir(parents=True, exist_ok=True)
        self.settings.metadata_path.mkdir(parents=True, exist_ok=True)
        self.settings.checkpoint_path.mkdir(parents=True, exist_ok=True)

        self._started = True
        logger.info("Storage manager started")

    async def stop(self) -> None:
        """Stop the storage manager and flush pending data."""
        await self.flush()
        self._started = False
        logger.info("Storage manager stopped")

    async def store_observation(self, observation: CrawlObservation) -> None:
        """
        Store a crawl observation.

        Args:
            observation: CrawlObservation to store
        """
        async with self._lock:
            self._observations_batch.append(observation.to_parquet_row())

            if len(self._observations_batch) >= self.settings.parquet_batch_size:
                await self._flush_observations()

    async def store_content(self, content: BaseSchema) -> None:
        """
        Store a content item (post, comment, etc.).

        Args:
            content: Content schema to store
        """
        async with self._lock:
            self._content_batch.append(content.to_parquet_row())

            if len(self._content_batch) >= self.settings.parquet_batch_size:
                await self._flush_content()

    async def store_metadata(self, record: dict) -> None:
        """
        Store a metadata record (JSONL).

        Args:
            record: Record to store
        """
        async with self._lock:
            self._metadata_batch.append(record)

            if len(self._metadata_batch) >= self.settings.jsonl_batch_size:
                await self._flush_metadata()

    async def store_raw(
        self,
        content: str | bytes,
        url: str,
        content_type: str,
    ) -> str:
        """
        Store raw response content.

        Args:
            content: Raw content
            url: Source URL
            content_type: Content type

        Returns:
            Path to stored file
        """
        date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        raw_dir = self.settings.raw_path / f"dt={date_str}"
        raw_dir.mkdir(parents=True, exist_ok=True)

        # Generate filename from URL hash
        from moltbook_analysis.utils.hashing import hash_for_dedup

        url_hash = hash_for_dedup(url)[:16]
        filename = f"{url_hash}.html"
        filepath = raw_dir / filename

        # Write content
        mode = "wb" if isinstance(content, bytes) else "w"
        encoding = None if isinstance(content, bytes) else "utf-8"

        with open(filepath, mode, encoding=encoding) as f:
            f.write(content)

        return str(filepath.relative_to(self.settings.base_path))

    async def flush(self) -> None:
        """Flush all pending batches to disk."""
        async with self._lock:
            await self._flush_observations()
            await self._flush_content()
            await self._flush_metadata()

        logger.info("Storage flushed")

    async def _flush_observations(self) -> None:
        """Flush observations batch to Parquet."""
        if not self._observations_batch:
            return

        await self._write_parquet(
            self._observations_batch,
            "observations",
        )
        self._observations_batch.clear()

    async def _flush_content(self) -> None:
        """Flush content batch to Parquet."""
        if not self._content_batch:
            return

        await self._write_parquet(
            self._content_batch,
            "content",
        )
        self._content_batch.clear()

    async def _flush_metadata(self) -> None:
        """Flush metadata batch to JSONL."""
        if not self._metadata_batch:
            return

        await self._write_jsonl(
            self._metadata_batch,
            "metadata",
        )
        self._metadata_batch.clear()

    async def _write_parquet(
        self,
        records: list[dict],
        table_name: str,
    ) -> None:
        """Write records to Parquet file with partitioning."""
        try:
            import polars as pl

            # Create DataFrame
            df = pl.DataFrame(records)

            # Generate path with date partition
            date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            output_dir = self.settings.parquet_path / f"dt={date_str}" / f"type={table_name}"
            output_dir.mkdir(parents=True, exist_ok=True)

            # Get file counter for rotation
            counter_key = f"{date_str}_{table_name}"
            self._file_counters[counter_key] = self._file_counters.get(counter_key, 0) + 1
            file_num = self._file_counters[counter_key]

            filename = f"data_{file_num:04d}.parquet"
            filepath = output_dir / filename

            # Write Parquet
            df.write_parquet(
                filepath,
                compression=self.settings.parquet_compression,
                compression_level=self.settings.parquet_compression_level,
            )

            logger.debug(
                "Parquet written",
                table=table_name,
                records=len(records),
                path=str(filepath),
            )

        except ImportError:
            logger.warning("Polars not available, falling back to PyArrow")
            await self._write_parquet_pyarrow(records, table_name)

        except Exception as e:
            logger.error("Parquet write failed", error=str(e))
            raise

    async def _write_parquet_pyarrow(
        self,
        records: list[dict],
        table_name: str,
    ) -> None:
        """Fallback Parquet writer using PyArrow."""
        import pyarrow as pa
        import pyarrow.parquet as pq

        # Create table
        table = pa.Table.from_pylist(records)

        # Generate path
        date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        output_dir = self.settings.parquet_path / f"dt={date_str}" / f"type={table_name}"
        output_dir.mkdir(parents=True, exist_ok=True)

        counter_key = f"{date_str}_{table_name}"
        self._file_counters[counter_key] = self._file_counters.get(counter_key, 0) + 1
        file_num = self._file_counters[counter_key]

        filename = f"data_{file_num:04d}.parquet"
        filepath = output_dir / filename

        # Write
        pq.write_table(
            table,
            filepath,
            compression=self.settings.parquet_compression,
        )

    async def _write_jsonl(
        self,
        records: list[dict],
        record_type: str,
    ) -> None:
        """Write records to JSONL file."""
        try:
            date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            output_dir = self.settings.metadata_path / f"dt={date_str}"
            output_dir.mkdir(parents=True, exist_ok=True)

            filename = f"{record_type}.jsonl"
            filepath = output_dir / filename

            # Append to file
            with open(filepath, "a", encoding="utf-8") as f:
                for record in records:
                    f.write(json.dumps(record, default=str) + "\n")

            logger.debug(
                "JSONL written",
                type=record_type,
                records=len(records),
                path=str(filepath),
            )

        except Exception as e:
            logger.error("JSONL write failed", error=str(e))
            raise

    async def save_checkpoint(self, checkpoint: dict) -> None:
        """
        Save checkpoint data.

        Args:
            checkpoint: Checkpoint dictionary
        """
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        filename = f"checkpoint_{timestamp}.json"
        filepath = self.settings.checkpoint_path / filename

        with open(filepath, "w") as f:
            json.dump(checkpoint, f, indent=2, default=str)

        logger.info("Checkpoint saved", path=str(filepath))

    async def load_checkpoint(self) -> Optional[dict]:
        """
        Load the most recent checkpoint.

        Returns:
            Checkpoint dictionary or None
        """
        checkpoints = sorted(self.settings.checkpoint_path.glob("checkpoint_*.json"))

        if not checkpoints:
            return None

        latest = checkpoints[-1]

        with open(latest) as f:
            checkpoint = json.load(f)

        logger.info("Checkpoint loaded", path=str(latest))
        return checkpoint

    async def get_stats(self) -> dict:
        """Get storage statistics."""
        def count_files(path: Path, pattern: str) -> tuple[int, int]:
            files = list(path.rglob(pattern))
            total_size = sum(f.stat().st_size for f in files)
            return len(files), total_size

        parquet_count, parquet_size = count_files(
            self.settings.parquet_path, "*.parquet"
        )
        jsonl_count, jsonl_size = count_files(
            self.settings.metadata_path, "*.jsonl"
        )
        raw_count, raw_size = count_files(
            self.settings.raw_path, "*"
        )

        return {
            "parquet": {
                "files": parquet_count,
                "size_bytes": parquet_size,
            },
            "jsonl": {
                "files": jsonl_count,
                "size_bytes": jsonl_size,
            },
            "raw": {
                "files": raw_count,
                "size_bytes": raw_size,
            },
            "pending": {
                "observations": len(self._observations_batch),
                "content": len(self._content_batch),
                "metadata": len(self._metadata_batch),
            },
        }
