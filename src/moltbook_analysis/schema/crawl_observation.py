"""
CrawlObservation schema for provenance tracking.

Records metadata about each crawl request for auditability.
"""

from datetime import datetime, timezone
from typing import Any, ClassVar, Optional

from pydantic import BaseModel, ConfigDict, Field

from moltbook_analysis.schema.base import BaseSchema, EntityType, RawRef


class FetchInfo(BaseModel):
    """HTTP fetch information."""

    model_config = ConfigDict(populate_by_name=True)

    request_url: str = Field(..., description="Requested URL")
    request_method: str = Field(default="GET", description="HTTP method")
    request_params: dict[str, Any] = Field(
        default_factory=dict, description="Query parameters"
    )
    http_status: int = Field(..., description="HTTP response status code")
    response_headers: dict[str, str] = Field(
        default_factory=dict, description="Response headers"
    )
    etag: Optional[str] = Field(default=None, description="ETag header")
    last_modified: Optional[str] = Field(
        default=None, description="Last-Modified header"
    )
    content_type: Optional[str] = Field(default=None, description="Content-Type header")
    content_length: Optional[int] = Field(
        default=None, description="Content-Length in bytes"
    )
    response_hash: Optional[str] = Field(
        default=None, description="Hash of response body"
    )
    response_time_ms: Optional[float] = Field(
        default=None, description="Response time in milliseconds"
    )


class RateLimitInfo(BaseModel):
    """Rate limit information from response."""

    model_config = ConfigDict(populate_by_name=True)

    used: Optional[int] = Field(default=None, description="Requests used")
    remaining: Optional[int] = Field(default=None, description="Requests remaining")
    reset_seconds: Optional[int] = Field(
        default=None, description="Seconds until reset"
    )
    limit: Optional[int] = Field(default=None, description="Total limit")


class CrawlPolicy(BaseModel):
    """Crawl policy compliance information."""

    model_config = ConfigDict(populate_by_name=True)

    robots_checked: bool = Field(default=True, description="robots.txt was checked")
    robots_allowed: bool = Field(default=True, description="robots.txt allows crawling")
    terms_checked: bool = Field(default=True, description="Terms of service checked")
    crawl_delay_respected: bool = Field(
        default=True, description="Crawl delay was respected"
    )
    auth_used: bool = Field(default=False, description="Authentication was used")


class CrawlObservation(BaseSchema):
    """
    Provenance record for a crawl observation.

    Records everything about how data was fetched for auditability
    and reproducibility.
    """

    entity_type: ClassVar[EntityType] = EntityType.CRAWL_OBSERVATION

    fetch: FetchInfo = Field(..., description="HTTP fetch information")
    rate_limit: Optional[RateLimitInfo] = Field(
        default=None, description="Rate limit information"
    )
    policy: CrawlPolicy = Field(
        default_factory=CrawlPolicy, description="Policy compliance"
    )
    raw_ref: list[RawRef] = Field(
        default_factory=list, description="References to raw data"
    )
    duration_ms: Optional[float] = Field(
        default=None, description="Total processing time"
    )
    retry_count: int = Field(default=0, description="Number of retries")
    error: Optional[str] = Field(default=None, description="Error message if failed")

    def _get_parquet_fields(self) -> dict[str, Any]:
        """Get Parquet-specific fields."""
        return {
            "request_url": self.fetch.request_url,
            "http_status": self.fetch.http_status,
            "content_type": self.fetch.content_type,
            "content_length": self.fetch.content_length,
            "response_time_ms": self.fetch.response_time_ms,
            "response_hash": self.fetch.response_hash,
            "etag": self.fetch.etag,
            "robots_allowed": self.policy.robots_allowed,
            "retry_count": self.retry_count,
            "error": self.error,
            "raw_path": self.raw_ref[0].path if self.raw_ref else None,
        }

    def set_raw_path(self, path: str) -> None:
        """
        Set the path to the raw stored response.

        Args:
            path: Path to raw stored file
        """
        if self.raw_ref:
            self.raw_ref[0].path = path
        else:
            self.raw_ref.append(RawRef(path=path))

    @property
    def raw_path(self) -> Optional[str]:
        """Get the raw storage path."""
        return self.raw_ref[0].path if self.raw_ref else None

    @raw_path.setter
    def raw_path(self, value: str) -> None:
        """Set the raw storage path."""
        self.set_raw_path(value)

    @classmethod
    def create(
        cls,
        url: str,
        status: int,
        content_type: Optional[str] = None,
        content_length: Optional[int] = None,
        response_hash: Optional[str] = None,
        response_time_ms: Optional[float] = None,
        raw_path: Optional[str] = None,
        job_id: Optional[str] = None,
        error: Optional[str] = None,
    ) -> "CrawlObservation":
        """
        Factory method to create a CrawlObservation.

        Args:
            url: Requested URL
            status: HTTP status code
            content_type: Response content type
            content_length: Response content length
            response_hash: Hash of response body
            response_time_ms: Response time in milliseconds
            raw_path: Path to raw stored response
            job_id: Crawl job identifier
            error: Error message if failed

        Returns:
            CrawlObservation instance
        """
        fetch = FetchInfo(
            request_url=url,
            http_status=status,
            content_type=content_type,
            content_length=content_length,
            response_hash=response_hash,
            response_time_ms=response_time_ms,
        )

        raw_ref = []
        if raw_path:
            raw_ref.append(RawRef(path=raw_path))

        return cls(
            fetch=fetch,
            raw_ref=raw_ref,
            error=error,
        )
