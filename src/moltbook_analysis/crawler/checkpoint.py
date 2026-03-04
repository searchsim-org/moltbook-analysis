"""
Checkpoint management for crawler state persistence.

Enables stop/start/resume functionality.
"""

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from moltbook_analysis.utils.logging import get_logger

logger = get_logger(__name__)


class CheckpointManager:
    """
    Manages crawler state checkpoints for resume capability.

    Features:
    - Periodic state snapshots
    - Atomic checkpoint writes
    - Checkpoint rotation
    - State restoration
    """

    def __init__(
        self,
        checkpoint_dir: Path,
        max_checkpoints: int = 5,
    ) -> None:
        """
        Initialize the checkpoint manager.

        Args:
            checkpoint_dir: Directory for checkpoint files
            max_checkpoints: Maximum checkpoints to retain
        """
        self.checkpoint_dir = Path(checkpoint_dir)
        self.max_checkpoints = max_checkpoints

        # Ensure directory exists
        self.checkpoint_dir.mkdir(parents=True, exist_ok=True)

        logger.info(
            "Checkpoint manager initialized",
            checkpoint_dir=str(checkpoint_dir),
            max_checkpoints=max_checkpoints,
        )

    async def save(self, state: dict[str, Any], job_id: Optional[str] = None) -> Path:
        """
        Save a checkpoint.

        Args:
            state: State dictionary to save
            job_id: Optional job identifier

        Returns:
            Path to saved checkpoint
        """
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        job_prefix = f"{job_id}_" if job_id else ""
        filename = f"checkpoint_{job_prefix}{timestamp}.json"
        filepath = self.checkpoint_dir / filename

        # Add metadata
        checkpoint_data = {
            "version": "1.0",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "job_id": job_id,
            "state": state,
        }

        # Write atomically (write to temp, then rename)
        temp_path = filepath.with_suffix(".tmp")

        try:
            with open(temp_path, "w") as f:
                json.dump(checkpoint_data, f, indent=2, default=str)

            temp_path.rename(filepath)

            logger.info("Checkpoint saved", path=str(filepath))

            # Rotate old checkpoints
            await self._rotate_checkpoints()

            return filepath

        except Exception as e:
            logger.error("Checkpoint save failed", error=str(e))
            if temp_path.exists():
                temp_path.unlink()
            raise

    async def load_latest(self, job_id: Optional[str] = None) -> Optional[dict[str, Any]]:
        """
        Load the most recent checkpoint.

        Args:
            job_id: Optional job identifier to filter

        Returns:
            State dictionary or None if no checkpoint found
        """
        checkpoints = self._list_checkpoints(job_id)

        if not checkpoints:
            logger.info("No checkpoints found")
            return None

        # Get most recent
        latest = checkpoints[-1]

        try:
            with open(latest) as f:
                checkpoint_data = json.load(f)

            logger.info(
                "Checkpoint loaded",
                path=str(latest),
                timestamp=checkpoint_data.get("timestamp"),
            )

            return checkpoint_data.get("state", {})

        except Exception as e:
            logger.error("Checkpoint load failed", path=str(latest), error=str(e))
            return None

    async def load(self, filepath: Path) -> Optional[dict[str, Any]]:
        """
        Load a specific checkpoint.

        Args:
            filepath: Path to checkpoint file

        Returns:
            State dictionary or None
        """
        try:
            with open(filepath) as f:
                checkpoint_data = json.load(f)

            logger.info("Checkpoint loaded", path=str(filepath))
            return checkpoint_data.get("state", {})

        except Exception as e:
            logger.error("Checkpoint load failed", path=str(filepath), error=str(e))
            return None

    def list_checkpoints(self, job_id: Optional[str] = None) -> list[dict]:
        """
        List available checkpoints.

        Args:
            job_id: Optional job identifier to filter

        Returns:
            List of checkpoint info dictionaries
        """
        checkpoints = self._list_checkpoints(job_id)

        result = []
        for path in checkpoints:
            try:
                with open(path) as f:
                    data = json.load(f)

                result.append({
                    "path": str(path),
                    "timestamp": data.get("timestamp"),
                    "job_id": data.get("job_id"),
                    "size_bytes": path.stat().st_size,
                })
            except Exception:
                result.append({
                    "path": str(path),
                    "error": "Unable to read",
                })

        return result

    async def delete(self, filepath: Path) -> bool:
        """
        Delete a checkpoint.

        Args:
            filepath: Path to checkpoint file

        Returns:
            True if deleted
        """
        try:
            filepath.unlink()
            logger.info("Checkpoint deleted", path=str(filepath))
            return True
        except Exception as e:
            logger.error("Checkpoint delete failed", path=str(filepath), error=str(e))
            return False

    async def clear(self, job_id: Optional[str] = None) -> int:
        """
        Clear all checkpoints.

        Args:
            job_id: Optional job identifier to filter

        Returns:
            Number of checkpoints deleted
        """
        checkpoints = self._list_checkpoints(job_id)
        deleted = 0

        for path in checkpoints:
            try:
                path.unlink()
                deleted += 1
            except Exception:
                pass

        logger.info("Checkpoints cleared", count=deleted)
        return deleted

    def _list_checkpoints(self, job_id: Optional[str] = None) -> list[Path]:
        """List checkpoint files sorted by time."""
        pattern = f"checkpoint_{job_id}_*.json" if job_id else "checkpoint_*.json"
        checkpoints = list(self.checkpoint_dir.glob(pattern))
        return sorted(checkpoints)

    async def _rotate_checkpoints(self) -> None:
        """Remove old checkpoints exceeding max_checkpoints."""
        checkpoints = self._list_checkpoints()

        if len(checkpoints) <= self.max_checkpoints:
            return

        # Remove oldest
        to_remove = checkpoints[: -self.max_checkpoints]
        for path in to_remove:
            try:
                path.unlink()
                logger.debug("Old checkpoint removed", path=str(path))
            except Exception:
                pass
