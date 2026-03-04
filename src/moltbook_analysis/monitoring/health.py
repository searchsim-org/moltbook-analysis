"""
Health check endpoints and monitoring.

Provides health status for crawler components and dependencies.
"""

import asyncio
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Optional

from moltbook_analysis.utils.logging import get_logger

logger = get_logger(__name__)


class HealthStatus(str, Enum):
    """Health status levels."""

    HEALTHY = "healthy"
    DEGRADED = "degraded"
    UNHEALTHY = "unhealthy"
    UNKNOWN = "unknown"


@dataclass
class ComponentHealth:
    """Health status of a single component."""

    name: str
    status: HealthStatus
    message: Optional[str] = None
    latency_ms: Optional[float] = None
    last_check: Optional[datetime] = None
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class SystemHealth:
    """Overall system health."""

    status: HealthStatus
    components: list[ComponentHealth]
    timestamp: datetime
    uptime_seconds: float
    version: str = "1.0.0"


class HealthChecker:
    """
    Health checker for crawler components.

    Monitors:
    - Redis connectivity
    - Storage availability
    - Crawler state
    - Resource usage
    """

    def __init__(
        self,
        check_interval: float = 30.0,
        timeout: float = 5.0,
    ) -> None:
        """
        Initialize health checker.

        Args:
            check_interval: Seconds between automatic checks
            timeout: Timeout for individual checks
        """
        self.check_interval = check_interval
        self.timeout = timeout

        self._start_time = time.time()
        self._checks: dict[str, Callable[[], ComponentHealth]] = {}
        self._last_results: dict[str, ComponentHealth] = {}
        self._running = False
        self._check_task: Optional[asyncio.Task] = None

        # Register default checks
        self._register_default_checks()

        logger.info("HealthChecker initialized", check_interval=check_interval)

    def _register_default_checks(self) -> None:
        """Register default health checks."""
        self.register_check("disk", self._check_disk_space)
        self.register_check("memory", self._check_memory)

    def register_check(
        self,
        name: str,
        check_fn: Callable[[], ComponentHealth],
    ) -> None:
        """
        Register a health check.

        Args:
            name: Check name
            check_fn: Function that returns ComponentHealth
        """
        self._checks[name] = check_fn
        logger.debug("Registered health check", name=name)

    def unregister_check(self, name: str) -> bool:
        """
        Unregister a health check.

        Args:
            name: Check name

        Returns:
            True if check was removed
        """
        if name in self._checks:
            del self._checks[name]
            return True
        return False

    async def check_all(self) -> SystemHealth:
        """
        Run all health checks.

        Returns:
            SystemHealth with all component statuses
        """
        components = []
        tasks = []

        for name, check_fn in self._checks.items():
            task = asyncio.create_task(self._run_check(name, check_fn))
            tasks.append((name, task))

        for name, task in tasks:
            try:
                result = await asyncio.wait_for(task, timeout=self.timeout)
                components.append(result)
                self._last_results[name] = result
            except asyncio.TimeoutError:
                result = ComponentHealth(
                    name=name,
                    status=HealthStatus.UNHEALTHY,
                    message="Check timed out",
                    last_check=datetime.utcnow(),
                )
                components.append(result)
                self._last_results[name] = result

        # Determine overall status
        overall_status = self._calculate_overall_status(components)

        return SystemHealth(
            status=overall_status,
            components=components,
            timestamp=datetime.utcnow(),
            uptime_seconds=time.time() - self._start_time,
        )

    async def _run_check(
        self,
        name: str,
        check_fn: Callable,
    ) -> ComponentHealth:
        """Run a single health check with timing."""
        start = time.time()

        try:
            # Handle both sync and async check functions
            if asyncio.iscoroutinefunction(check_fn):
                result = await check_fn()
            else:
                result = check_fn()

            result.latency_ms = (time.time() - start) * 1000
            result.last_check = datetime.utcnow()
            return result

        except Exception as e:
            logger.warning(f"Health check failed: {name}", error=str(e))
            return ComponentHealth(
                name=name,
                status=HealthStatus.UNHEALTHY,
                message=str(e),
                latency_ms=(time.time() - start) * 1000,
                last_check=datetime.utcnow(),
            )

    def _calculate_overall_status(
        self,
        components: list[ComponentHealth],
    ) -> HealthStatus:
        """Calculate overall health from component statuses."""
        if not components:
            return HealthStatus.UNKNOWN

        statuses = [c.status for c in components]

        if all(s == HealthStatus.HEALTHY for s in statuses):
            return HealthStatus.HEALTHY
        elif any(s == HealthStatus.UNHEALTHY for s in statuses):
            return HealthStatus.UNHEALTHY
        elif any(s == HealthStatus.DEGRADED for s in statuses):
            return HealthStatus.DEGRADED

        return HealthStatus.UNKNOWN

    def _check_disk_space(self) -> ComponentHealth:
        """Check available disk space."""
        try:
            import shutil

            # Check current working directory
            total, used, free = shutil.disk_usage(".")
            free_percent = (free / total) * 100

            if free_percent < 5:
                status = HealthStatus.UNHEALTHY
                message = f"Critical: only {free_percent:.1f}% disk space free"
            elif free_percent < 15:
                status = HealthStatus.DEGRADED
                message = f"Warning: only {free_percent:.1f}% disk space free"
            else:
                status = HealthStatus.HEALTHY
                message = f"{free_percent:.1f}% disk space free"

            return ComponentHealth(
                name="disk",
                status=status,
                message=message,
                details={
                    "total_gb": total / (1024**3),
                    "used_gb": used / (1024**3),
                    "free_gb": free / (1024**3),
                    "free_percent": free_percent,
                },
            )

        except Exception as e:
            return ComponentHealth(
                name="disk",
                status=HealthStatus.UNKNOWN,
                message=str(e),
            )

    def _check_memory(self) -> ComponentHealth:
        """Check memory usage."""
        try:
            import psutil

            memory = psutil.virtual_memory()
            used_percent = memory.percent

            if used_percent > 95:
                status = HealthStatus.UNHEALTHY
                message = f"Critical: {used_percent}% memory used"
            elif used_percent > 85:
                status = HealthStatus.DEGRADED
                message = f"Warning: {used_percent}% memory used"
            else:
                status = HealthStatus.HEALTHY
                message = f"{used_percent}% memory used"

            return ComponentHealth(
                name="memory",
                status=status,
                message=message,
                details={
                    "total_gb": memory.total / (1024**3),
                    "available_gb": memory.available / (1024**3),
                    "used_percent": used_percent,
                },
            )

        except ImportError:
            return ComponentHealth(
                name="memory",
                status=HealthStatus.UNKNOWN,
                message="psutil not available",
            )
        except Exception as e:
            return ComponentHealth(
                name="memory",
                status=HealthStatus.UNKNOWN,
                message=str(e),
            )

    async def start_background_checks(self) -> None:
        """Start background health check loop."""
        if self._running:
            return

        self._running = True
        self._check_task = asyncio.create_task(self._background_check_loop())
        logger.info("Started background health checks")

    async def stop_background_checks(self) -> None:
        """Stop background health check loop."""
        self._running = False
        if self._check_task:
            self._check_task.cancel()
            try:
                await self._check_task
            except asyncio.CancelledError:
                pass
        logger.info("Stopped background health checks")

    async def _background_check_loop(self) -> None:
        """Background loop for periodic health checks."""
        while self._running:
            try:
                await self.check_all()
            except Exception as e:
                logger.error("Background health check failed", error=str(e))

            await asyncio.sleep(self.check_interval)

    def get_last_results(self) -> dict[str, ComponentHealth]:
        """Get cached results from last check."""
        return self._last_results.copy()


class RedisHealthCheck:
    """Health check for Redis connection."""

    def __init__(self, redis_client: Any) -> None:
        """
        Initialize Redis health check.

        Args:
            redis_client: Redis client instance
        """
        self.redis = redis_client

    async def __call__(self) -> ComponentHealth:
        """Run Redis health check."""
        try:
            start = time.time()
            await self.redis.ping()
            latency = (time.time() - start) * 1000

            info = await self.redis.info("memory")

            return ComponentHealth(
                name="redis",
                status=HealthStatus.HEALTHY,
                message="Connected",
                latency_ms=latency,
                details={
                    "used_memory_mb": info.get("used_memory", 0) / (1024 * 1024),
                    "connected_clients": info.get("connected_clients"),
                },
            )

        except Exception as e:
            return ComponentHealth(
                name="redis",
                status=HealthStatus.UNHEALTHY,
                message=f"Connection failed: {e}",
            )


class StorageHealthCheck:
    """Health check for storage directories."""

    def __init__(self, data_path: Path) -> None:
        """
        Initialize storage health check.

        Args:
            data_path: Base data directory
        """
        self.data_path = Path(data_path)

    def __call__(self) -> ComponentHealth:
        """Run storage health check."""
        try:
            # Check if directory exists and is writable
            if not self.data_path.exists():
                return ComponentHealth(
                    name="storage",
                    status=HealthStatus.UNHEALTHY,
                    message="Data directory does not exist",
                )

            # Try to write a test file
            test_file = self.data_path / ".health_check"
            try:
                test_file.write_text("test")
                test_file.unlink()
            except PermissionError:
                return ComponentHealth(
                    name="storage",
                    status=HealthStatus.UNHEALTHY,
                    message="Data directory not writable",
                )

            # Count files
            parquet_count = len(list(self.data_path.rglob("*.parquet")))
            jsonl_count = len(list(self.data_path.rglob("*.jsonl*")))

            return ComponentHealth(
                name="storage",
                status=HealthStatus.HEALTHY,
                message="Storage accessible",
                details={
                    "path": str(self.data_path),
                    "parquet_files": parquet_count,
                    "jsonl_files": jsonl_count,
                },
            )

        except Exception as e:
            return ComponentHealth(
                name="storage",
                status=HealthStatus.UNHEALTHY,
                message=str(e),
            )


class CrawlerHealthCheck:
    """Health check for crawler state."""

    def __init__(self, crawler_engine: Any) -> None:
        """
        Initialize crawler health check.

        Args:
            crawler_engine: CrawlerEngine instance
        """
        self.crawler = crawler_engine

    async def __call__(self) -> ComponentHealth:
        """Run crawler health check."""
        try:
            stats = self.crawler.get_statistics()

            # Check if crawler is making progress
            if stats.get("is_running"):
                # Check for stalls
                last_fetch = stats.get("last_fetch_time")
                if last_fetch:
                    stall_threshold = timedelta(minutes=5)
                    if datetime.utcnow() - last_fetch > stall_threshold:
                        return ComponentHealth(
                            name="crawler",
                            status=HealthStatus.DEGRADED,
                            message="Crawler may be stalled",
                            details=stats,
                        )

                return ComponentHealth(
                    name="crawler",
                    status=HealthStatus.HEALTHY,
                    message="Crawler running",
                    details=stats,
                )
            else:
                return ComponentHealth(
                    name="crawler",
                    status=HealthStatus.HEALTHY,
                    message="Crawler stopped",
                    details=stats,
                )

        except Exception as e:
            return ComponentHealth(
                name="crawler",
                status=HealthStatus.UNKNOWN,
                message=str(e),
            )


class FrontierHealthCheck:
    """Health check for URL frontier."""

    def __init__(self, frontier_manager: Any) -> None:
        """
        Initialize frontier health check.

        Args:
            frontier_manager: FrontierManager instance
        """
        self.frontier = frontier_manager

    async def __call__(self) -> ComponentHealth:
        """Run frontier health check."""
        try:
            stats = await self.frontier.get_statistics()

            queue_size = stats.get("queue_size", 0)
            completed = stats.get("urls_completed", 0)

            # Check for empty frontier
            if queue_size == 0 and completed == 0:
                status = HealthStatus.DEGRADED
                message = "Frontier is empty - may need seeds"
            elif queue_size == 0:
                status = HealthStatus.HEALTHY
                message = "Frontier empty - crawl may be complete"
            else:
                status = HealthStatus.HEALTHY
                message = f"{queue_size} URLs queued"

            return ComponentHealth(
                name="frontier",
                status=status,
                message=message,
                details=stats,
            )

        except Exception as e:
            return ComponentHealth(
                name="frontier",
                status=HealthStatus.UNHEALTHY,
                message=str(e),
            )


def create_health_endpoint(checker: HealthChecker) -> Callable:
    """
    Create an async health endpoint handler.

    Args:
        checker: HealthChecker instance

    Returns:
        Async handler function
    """
    async def health_handler() -> dict[str, Any]:
        health = await checker.check_all()

        return {
            "status": health.status.value,
            "timestamp": health.timestamp.isoformat(),
            "uptime_seconds": health.uptime_seconds,
            "version": health.version,
            "components": [
                {
                    "name": c.name,
                    "status": c.status.value,
                    "message": c.message,
                    "latency_ms": c.latency_ms,
                    "last_check": c.last_check.isoformat() if c.last_check else None,
                    "details": c.details,
                }
                for c in health.components
            ],
        }

    return health_handler


def create_readiness_endpoint(checker: HealthChecker) -> Callable:
    """
    Create a readiness probe endpoint.

    Args:
        checker: HealthChecker instance

    Returns:
        Async handler function
    """
    async def readiness_handler() -> tuple[dict[str, Any], int]:
        health = await checker.check_all()

        response = {
            "ready": health.status != HealthStatus.UNHEALTHY,
            "status": health.status.value,
        }

        status_code = 200 if health.status != HealthStatus.UNHEALTHY else 503
        return response, status_code

    return readiness_handler


def create_liveness_endpoint() -> Callable:
    """
    Create a simple liveness probe endpoint.

    Returns:
        Handler function
    """
    def liveness_handler() -> dict[str, Any]:
        return {"alive": True, "timestamp": datetime.utcnow().isoformat()}

    return liveness_handler
