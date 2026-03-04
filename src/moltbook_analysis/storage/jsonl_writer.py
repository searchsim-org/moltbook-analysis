"""
JSONL writer for metadata and raw responses.

Writes metadata and raw crawl responses to JSONL files with optional compression.
"""

import asyncio
import gzip
import json
import zstandard as zstd
from datetime import datetime
from pathlib import Path
from typing import Any, Optional, TextIO, BinaryIO

from moltbook_analysis.utils.logging import get_logger

logger = get_logger(__name__)


class JSONLWriter:
    """
    JSONL writer with optional compression and rotation.

    Features:
    - Optional zstd or gzip compression
    - Automatic file rotation based on size
    - Buffered writing for performance
    - Date-based organization
    """

    def __init__(
        self,
        base_path: Path,
        file_prefix: str = "data",
        compression: Optional[str] = None,
        max_file_size_mb: int = 100,
        buffer_size: int = 100,
    ) -> None:
        """
        Initialize the JSONL writer.

        Args:
            base_path: Base directory for JSONL files
            file_prefix: Prefix for output files
            compression: Compression type (None, "zstd", "gzip")
            max_file_size_mb: Maximum file size before rotation
            buffer_size: Number of records to buffer before writing
        """
        self.base_path = Path(base_path)
        self.file_prefix = file_prefix
        self.compression = compression
        self.max_file_size_bytes = max_file_size_mb * 1024 * 1024
        self.buffer_size = buffer_size

        # Current file state
        self._current_file: Optional[Any] = None
        self._current_path: Optional[Path] = None
        self._current_size: int = 0
        self._file_counter: int = 0
        self._current_date: Optional[str] = None

        # Buffer
        self._buffer: list[dict] = []

        # Lock for thread safety
        self._lock = asyncio.Lock()

        # Statistics
        self._records_written: int = 0
        self._files_written: int = 0

        # Compression context for zstd
        self._zstd_compressor: Optional[zstd.ZstdCompressor] = None
        if compression == "zstd":
            self._zstd_compressor = zstd.ZstdCompressor(level=3)

        logger.info(
            "JSONLWriter initialized",
            base_path=str(base_path),
            compression=compression,
            max_file_size_mb=max_file_size_mb,
        )

    async def write(self, record: dict[str, Any]) -> None:
        """Write a single record."""
        async with self._lock:
            self._buffer.append(record)
            if len(self._buffer) >= self.buffer_size:
                await self._flush_buffer()

    async def write_batch(self, records: list[dict[str, Any]]) -> None:
        """Write a batch of records."""
        async with self._lock:
            self._buffer.extend(records)
            if len(self._buffer) >= self.buffer_size:
                await self._flush_buffer()

    async def _flush_buffer(self) -> None:
        """Flush buffer to disk."""
        if not self._buffer:
            return

        try:
            # Ensure we have an open file
            await self._ensure_file_open()

            # Write records
            for record in self._buffer:
                line = json.dumps(record, default=self._json_serializer) + "\n"
                line_bytes = line.encode("utf-8")

                if self.compression == "zstd":
                    compressed = self._zstd_compressor.compress(line_bytes)
                    self._current_file.write(compressed)
                    self._current_size += len(compressed)
                elif self.compression == "gzip":
                    self._current_file.write(line)
                    self._current_size += len(line_bytes)
                else:
                    self._current_file.write(line)
                    self._current_size += len(line_bytes)

            self._records_written += len(self._buffer)
            self._buffer = []

            # Check if rotation is needed
            if self._current_size >= self.max_file_size_bytes:
                await self._rotate_file()

        except Exception as e:
            logger.error("Failed to flush JSONL buffer", error=str(e))
            raise

    async def _ensure_file_open(self) -> None:
        """Ensure we have an open file for writing."""
        current_date = datetime.utcnow().strftime("%Y-%m-%d")

        # Check if we need a new file (date changed or no file open)
        if self._current_file is None or self._current_date != current_date:
            await self._rotate_file()
            self._current_date = current_date

    async def _rotate_file(self) -> None:
        """Close current file and open a new one."""
        # Close existing file
        if self._current_file is not None:
            self._current_file.close()
            self._files_written += 1
            logger.debug("Rotated JSONL file", path=str(self._current_path))

        # Create new file path
        current_date = datetime.utcnow().strftime("%Y-%m-%d")
        dir_path = self.base_path / f"dt={current_date}"
        dir_path.mkdir(parents=True, exist_ok=True)

        # Find next file number
        if self._current_date != current_date:
            self._file_counter = 0
            self._current_date = current_date
        else:
            self._file_counter += 1

        # Build filename with appropriate extension
        ext = ".jsonl"
        if self.compression == "zstd":
            ext = ".jsonl.zst"
        elif self.compression == "gzip":
            ext = ".jsonl.gz"

        file_path = dir_path / f"{self.file_prefix}_{self._file_counter:04d}{ext}"
        self._current_path = file_path

        # Open file with appropriate mode
        if self.compression == "gzip":
            self._current_file = gzip.open(file_path, "wt", encoding="utf-8")
        elif self.compression == "zstd":
            self._current_file = open(file_path, "wb")
        else:
            self._current_file = open(file_path, "w", encoding="utf-8")

        self._current_size = 0
        logger.debug("Opened new JSONL file", path=str(file_path))

    def _json_serializer(self, obj: Any) -> Any:
        """Custom JSON serializer for special types."""
        if isinstance(obj, datetime):
            return obj.isoformat()
        if isinstance(obj, bytes):
            return obj.decode("utf-8", errors="replace")
        if hasattr(obj, "model_dump"):
            return obj.model_dump()
        if hasattr(obj, "__dict__"):
            return obj.__dict__
        raise TypeError(f"Object of type {type(obj)} is not JSON serializable")

    async def flush(self) -> None:
        """Flush any buffered data to disk."""
        async with self._lock:
            await self._flush_buffer()
            if self._current_file:
                self._current_file.flush()

    async def close(self) -> None:
        """Close writer and flush remaining data."""
        async with self._lock:
            await self._flush_buffer()
            if self._current_file:
                self._current_file.close()
                self._files_written += 1
                self._current_file = None

        logger.info(
            "JSONLWriter closed",
            records_written=self._records_written,
            files_written=self._files_written,
        )

    def get_statistics(self) -> dict[str, Any]:
        """Get writer statistics."""
        return {
            "records_written": self._records_written,
            "files_written": self._files_written,
            "buffer_size": len(self._buffer),
            "current_file_size_bytes": self._current_size,
        }


class RawResponseWriter:
    """
    Specialized writer for raw HTTP responses.

    Stores raw HTML/content with minimal processing for reproducibility.
    """

    def __init__(
        self,
        base_path: Path,
        compression: str = "zstd",
    ) -> None:
        """
        Initialize the raw response writer.

        Args:
            base_path: Base directory for raw responses
            compression: Compression type ("zstd" or "gzip")
        """
        self.base_path = Path(base_path)
        self.compression = compression
        self._lock = asyncio.Lock()
        self._records_written: int = 0

        # Use JSONL writer internally
        self._writer = JSONLWriter(
            base_path=base_path,
            file_prefix="responses",
            compression=compression,
            max_file_size_mb=500,  # Larger files for raw content
            buffer_size=50,
        )

        logger.info(
            "RawResponseWriter initialized",
            base_path=str(base_path),
        )

    async def write_response(
        self,
        url: str,
        content: bytes,
        headers: dict[str, str],
        status_code: int,
        fetch_time: datetime,
    ) -> str:
        """
        Write a raw HTTP response.

        Args:
            url: Request URL
            content: Response body bytes
            headers: Response headers
            status_code: HTTP status code
            fetch_time: Time of fetch

        Returns:
            Reference path for the stored response
        """
        # Create record
        record = {
            "url": url,
            "status_code": status_code,
            "headers": headers,
            "content_base64": None,
            "content_text": None,
            "fetch_time": fetch_time.isoformat(),
            "content_length": len(content),
        }

        # Store content as text if possible, otherwise base64
        content_type = headers.get("content-type", "").lower()
        if "text" in content_type or "json" in content_type or "xml" in content_type:
            try:
                record["content_text"] = content.decode("utf-8")
            except UnicodeDecodeError:
                import base64
                record["content_base64"] = base64.b64encode(content).decode("ascii")
        else:
            import base64
            record["content_base64"] = base64.b64encode(content).decode("ascii")

        await self._writer.write(record)
        self._records_written += 1

        # Return reference path
        date_str = fetch_time.strftime("%Y-%m-%d")
        return f"raw/dt={date_str}/{url}"

    async def flush(self) -> None:
        """Flush buffered data."""
        await self._writer.flush()

    async def close(self) -> None:
        """Close writer."""
        await self._writer.close()

    def get_statistics(self) -> dict[str, Any]:
        """Get writer statistics."""
        return {
            "responses_written": self._records_written,
            **self._writer.get_statistics(),
        }
