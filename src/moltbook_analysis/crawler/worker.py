"""
Async worker pool for the crawler.

Manages concurrent crawl workers with resource limits and error handling.
"""

import asyncio
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Callable, Coroutine, Optional

from moltbook_analysis.utils.logging import get_logger

logger = get_logger(__name__)


class WorkerState(str, Enum):
    """States a worker can be in."""

    IDLE = "idle"
    WORKING = "working"
    PAUSED = "paused"
    STOPPED = "stopped"
    ERROR = "error"


@dataclass
class WorkerStats:
    """Statistics for a single worker."""

    worker_id: int
    state: WorkerState = WorkerState.IDLE
    tasks_completed: int = 0
    tasks_failed: int = 0
    current_task: Optional[str] = None
    started_at: Optional[datetime] = None
    last_active: Optional[datetime] = None
    errors: list[str] = field(default_factory=list)


@dataclass
class PoolStats:
    """Statistics for the entire worker pool."""

    total_workers: int
    active_workers: int
    idle_workers: int
    paused_workers: int
    total_tasks_completed: int
    total_tasks_failed: int
    uptime_seconds: float
    workers: list[WorkerStats]


class WorkerPool:
    """
    Async worker pool for parallel task processing.

    Features:
    - Configurable number of workers
    - Graceful shutdown with task completion
    - Individual worker pause/resume
    - Error isolation between workers
    - Statistics tracking
    """

    def __init__(
        self,
        num_workers: int,
        task_handler: Callable[[Any], Coroutine[Any, Any, Any]],
        task_source: Callable[[], Coroutine[Any, Any, Optional[Any]]],
        error_handler: Optional[Callable[[Exception, Any], Coroutine[Any, Any, None]]] = None,
        max_errors_per_worker: int = 10,
    ) -> None:
        """
        Initialize the worker pool.

        Args:
            num_workers: Number of concurrent workers
            task_handler: Async function to process tasks
            task_source: Async function that returns next task (None if empty)
            error_handler: Optional async function to handle errors
            max_errors_per_worker: Max consecutive errors before worker stops
        """
        self.num_workers = num_workers
        self.task_handler = task_handler
        self.task_source = task_source
        self.error_handler = error_handler
        self.max_errors_per_worker = max_errors_per_worker

        self._workers: list[asyncio.Task] = []
        self._worker_stats: dict[int, WorkerStats] = {}
        self._running = False
        self._paused = False
        self._start_time: Optional[datetime] = None

        # Control events
        self._pause_event = asyncio.Event()
        self._pause_event.set()  # Not paused by default
        self._stop_event = asyncio.Event()

        logger.info(
            "WorkerPool initialized",
            num_workers=num_workers,
            max_errors_per_worker=max_errors_per_worker,
        )

    async def start(self) -> None:
        """Start all workers."""
        if self._running:
            logger.warning("Worker pool already running")
            return

        self._running = True
        self._start_time = datetime.utcnow()
        self._stop_event.clear()
        self._pause_event.set()

        # Initialize worker stats
        for i in range(self.num_workers):
            self._worker_stats[i] = WorkerStats(
                worker_id=i,
                started_at=datetime.utcnow(),
            )

        # Start worker tasks
        self._workers = [
            asyncio.create_task(self._worker_loop(i))
            for i in range(self.num_workers)
        ]

        logger.info("Worker pool started", num_workers=self.num_workers)

    async def stop(self, timeout: float = 30.0) -> None:
        """
        Stop all workers gracefully.

        Args:
            timeout: Maximum seconds to wait for workers to finish
        """
        if not self._running:
            return

        logger.info("Stopping worker pool...")
        self._running = False
        self._stop_event.set()
        self._pause_event.set()  # Unpause if paused

        # Wait for workers to finish current tasks
        if self._workers:
            done, pending = await asyncio.wait(
                self._workers,
                timeout=timeout,
            )

            # Cancel any still-running workers
            for task in pending:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

        self._workers = []
        logger.info("Worker pool stopped")

    async def pause(self) -> None:
        """Pause all workers (they will finish current task first)."""
        self._paused = True
        self._pause_event.clear()

        for stats in self._worker_stats.values():
            if stats.state == WorkerState.IDLE:
                stats.state = WorkerState.PAUSED

        logger.info("Worker pool paused")

    async def resume(self) -> None:
        """Resume all paused workers."""
        self._paused = False
        self._pause_event.set()

        for stats in self._worker_stats.values():
            if stats.state == WorkerState.PAUSED:
                stats.state = WorkerState.IDLE

        logger.info("Worker pool resumed")

    async def _worker_loop(self, worker_id: int) -> None:
        """Main loop for a single worker."""
        stats = self._worker_stats[worker_id]
        consecutive_errors = 0

        logger.debug(f"Worker {worker_id} started")

        while not self._stop_event.is_set():
            # Check for pause
            await self._pause_event.wait()

            if self._stop_event.is_set():
                break

            # Get next task
            try:
                task = await self.task_source()
            except Exception as e:
                logger.error(f"Worker {worker_id} failed to get task", error=str(e))
                await asyncio.sleep(1)
                continue

            if task is None:
                # No tasks available, wait a bit
                stats.state = WorkerState.IDLE
                stats.current_task = None
                await asyncio.sleep(0.1)
                continue

            # Process task
            stats.state = WorkerState.WORKING
            stats.current_task = str(task)[:100]  # Truncate for display
            stats.last_active = datetime.utcnow()

            try:
                await self.task_handler(task)
                stats.tasks_completed += 1
                consecutive_errors = 0

            except asyncio.CancelledError:
                raise

            except Exception as e:
                stats.tasks_failed += 1
                consecutive_errors += 1
                stats.errors.append(f"{datetime.utcnow().isoformat()}: {str(e)[:200]}")

                # Keep only recent errors
                if len(stats.errors) > 50:
                    stats.errors = stats.errors[-50:]

                logger.warning(
                    f"Worker {worker_id} task failed",
                    error=str(e),
                    consecutive_errors=consecutive_errors,
                )

                if self.error_handler:
                    try:
                        await self.error_handler(e, task)
                    except Exception as handler_error:
                        logger.error(
                            f"Error handler failed",
                            error=str(handler_error),
                        )

                # Check if worker should stop due to too many errors
                if consecutive_errors >= self.max_errors_per_worker:
                    logger.error(
                        f"Worker {worker_id} stopping due to too many errors",
                        consecutive_errors=consecutive_errors,
                    )
                    stats.state = WorkerState.ERROR
                    break

            finally:
                stats.current_task = None

        stats.state = WorkerState.STOPPED
        logger.debug(f"Worker {worker_id} stopped")

    def get_statistics(self) -> PoolStats:
        """Get pool statistics."""
        workers = list(self._worker_stats.values())

        active = sum(1 for w in workers if w.state == WorkerState.WORKING)
        idle = sum(1 for w in workers if w.state == WorkerState.IDLE)
        paused = sum(1 for w in workers if w.state == WorkerState.PAUSED)

        uptime = 0.0
        if self._start_time:
            uptime = (datetime.utcnow() - self._start_time).total_seconds()

        return PoolStats(
            total_workers=len(workers),
            active_workers=active,
            idle_workers=idle,
            paused_workers=paused,
            total_tasks_completed=sum(w.tasks_completed for w in workers),
            total_tasks_failed=sum(w.tasks_failed for w in workers),
            uptime_seconds=uptime,
            workers=workers,
        )

    @property
    def is_running(self) -> bool:
        """Check if pool is running."""
        return self._running

    @property
    def is_paused(self) -> bool:
        """Check if pool is paused."""
        return self._paused


class RateLimitedWorkerPool(WorkerPool):
    """
    Worker pool with built-in rate limiting.

    Extends WorkerPool with per-domain rate limiting support.
    """

    def __init__(
        self,
        num_workers: int,
        task_handler: Callable[[Any], Coroutine[Any, Any, Any]],
        task_source: Callable[[], Coroutine[Any, Any, Optional[Any]]],
        rate_limiter: Any,  # RateLimiter instance
        **kwargs,
    ) -> None:
        """
        Initialize rate-limited worker pool.

        Args:
            num_workers: Number of concurrent workers
            task_handler: Async function to process tasks
            task_source: Async function that returns next task
            rate_limiter: RateLimiter instance for request throttling
            **kwargs: Additional arguments for WorkerPool
        """
        super().__init__(num_workers, task_handler, task_source, **kwargs)
        self.rate_limiter = rate_limiter

    async def _worker_loop(self, worker_id: int) -> None:
        """Main loop with rate limiting."""
        stats = self._worker_stats[worker_id]
        consecutive_errors = 0

        logger.debug(f"Rate-limited worker {worker_id} started")

        while not self._stop_event.is_set():
            # Check for pause
            await self._pause_event.wait()

            if self._stop_event.is_set():
                break

            # Get next task
            try:
                task = await self.task_source()
            except Exception as e:
                logger.error(f"Worker {worker_id} failed to get task", error=str(e))
                await asyncio.sleep(1)
                continue

            if task is None:
                stats.state = WorkerState.IDLE
                stats.current_task = None
                await asyncio.sleep(0.1)
                continue

            # Apply rate limiting
            try:
                # Extract URL for rate limiting (task should have url attribute)
                url = getattr(task, "url", None) or task.get("url") if isinstance(task, dict) else str(task)
                if url and self.rate_limiter:
                    delay = await self.rate_limiter.acquire(url)
                    if delay > 0:
                        await asyncio.sleep(delay)
            except Exception as e:
                logger.warning(f"Rate limiter error", error=str(e))

            # Process task (same as parent)
            stats.state = WorkerState.WORKING
            stats.current_task = str(task)[:100]
            stats.last_active = datetime.utcnow()

            try:
                await self.task_handler(task)
                stats.tasks_completed += 1
                consecutive_errors = 0

            except asyncio.CancelledError:
                raise

            except Exception as e:
                stats.tasks_failed += 1
                consecutive_errors += 1
                stats.errors.append(f"{datetime.utcnow().isoformat()}: {str(e)[:200]}")

                if len(stats.errors) > 50:
                    stats.errors = stats.errors[-50:]

                logger.warning(
                    f"Worker {worker_id} task failed",
                    error=str(e),
                )

                # Report error to rate limiter for backoff
                if self.rate_limiter and hasattr(self.rate_limiter, "report_error"):
                    try:
                        url = getattr(task, "url", None) or task.get("url") if isinstance(task, dict) else str(task)
                        if url:
                            await self.rate_limiter.report_error(url)
                    except Exception:
                        pass

                if self.error_handler:
                    try:
                        await self.error_handler(e, task)
                    except Exception:
                        pass

                if consecutive_errors >= self.max_errors_per_worker:
                    stats.state = WorkerState.ERROR
                    break

            finally:
                stats.current_task = None

        stats.state = WorkerState.STOPPED
        logger.debug(f"Worker {worker_id} stopped")


class BatchWorkerPool:
    """
    Worker pool that processes tasks in batches.

    Useful for batch database writes or API calls.
    """

    def __init__(
        self,
        num_workers: int,
        batch_handler: Callable[[list[Any]], Coroutine[Any, Any, Any]],
        batch_size: int = 100,
        flush_interval: float = 5.0,
    ) -> None:
        """
        Initialize batch worker pool.

        Args:
            num_workers: Number of concurrent workers
            batch_handler: Async function to process batches
            batch_size: Maximum items per batch
            flush_interval: Seconds between forced flushes
        """
        self.num_workers = num_workers
        self.batch_handler = batch_handler
        self.batch_size = batch_size
        self.flush_interval = flush_interval

        self._queue: asyncio.Queue = asyncio.Queue()
        self._workers: list[asyncio.Task] = []
        self._running = False
        self._flush_task: Optional[asyncio.Task] = None

        self._batches_processed = 0
        self._items_processed = 0

    async def start(self) -> None:
        """Start batch workers."""
        self._running = True

        self._workers = [
            asyncio.create_task(self._batch_worker(i))
            for i in range(self.num_workers)
        ]

        self._flush_task = asyncio.create_task(self._flush_loop())
        logger.info("Batch worker pool started", num_workers=self.num_workers)

    async def stop(self) -> None:
        """Stop and flush remaining items."""
        self._running = False

        if self._flush_task:
            self._flush_task.cancel()

        # Signal workers to stop
        for _ in self._workers:
            await self._queue.put(None)

        # Wait for workers
        await asyncio.gather(*self._workers, return_exceptions=True)
        self._workers = []

        logger.info(
            "Batch worker pool stopped",
            batches_processed=self._batches_processed,
            items_processed=self._items_processed,
        )

    async def add(self, item: Any) -> None:
        """Add item to be processed."""
        await self._queue.put(item)

    async def _batch_worker(self, worker_id: int) -> None:
        """Process items in batches."""
        batch = []

        while self._running or not self._queue.empty():
            try:
                item = await asyncio.wait_for(
                    self._queue.get(),
                    timeout=self.flush_interval,
                )

                if item is None:  # Stop signal
                    break

                batch.append(item)

                if len(batch) >= self.batch_size:
                    await self._process_batch(batch)
                    batch = []

            except asyncio.TimeoutError:
                # Flush partial batch on timeout
                if batch:
                    await self._process_batch(batch)
                    batch = []

        # Process remaining items
        if batch:
            await self._process_batch(batch)

    async def _process_batch(self, batch: list[Any]) -> None:
        """Process a single batch."""
        try:
            await self.batch_handler(batch)
            self._batches_processed += 1
            self._items_processed += len(batch)
        except Exception as e:
            logger.error(f"Batch processing failed", error=str(e), batch_size=len(batch))

    async def _flush_loop(self) -> None:
        """Periodically trigger batch flushes."""
        while self._running:
            await asyncio.sleep(self.flush_interval)
            # Workers handle flushing via timeout

    def get_statistics(self) -> dict[str, Any]:
        """Get batch pool statistics."""
        return {
            "batches_processed": self._batches_processed,
            "items_processed": self._items_processed,
            "queue_size": self._queue.qsize(),
            "running": self._running,
        }
