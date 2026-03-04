"""
Base schema classes with JSON-LD context for structured microdata.

All schema classes follow the JSON-LD specification and support
serialization to both JSON and Parquet formats.
"""

from abc import ABC, abstractmethod
from datetime import datetime, timezone
from enum import Enum
from typing import Any, ClassVar, Optional

from pydantic import BaseModel, ConfigDict, Field

from moltbook_analysis.utils.hashing import generate_ulid


class SchemaContext:
    """JSON-LD context definition for Moltbook-analysis schemas."""

    # Context URL (would be hosted in production)
    CONTEXT_URL = "https://moltbook-analysis.org/ns/v1"

    # Inline context for self-contained records
    INLINE_CONTEXT = {
        "@context": {
            "ss": "https://moltbook-analysis.org/ns#",
            "schema": "http://schema.org/",
            "prov": "http://www.w3.org/ns/prov#",
            "global_id": "ss:global_id",
            "source_id": "ss:source_id",
            "canonical_url": "schema:url",
            "observed_at": "prov:generatedAtTime",
            "created_at": "schema:dateCreated",
            "text": "schema:text",
            "name": "schema:name",
            "mentions": "schema:mentions",
            "inCommunity": "ss:inCommunity",
            "replyTo": "ss:replyTo",
            "threadRoot": "ss:threadRoot",
            "actor": "ss:actor",
            "target": "ss:target",
        }
    }

    # Schema version for compatibility tracking
    SCHEMA_VERSION = "1.0.0"


class AccessTier(str, Enum):
    """Access tier for governance controls."""

    PUBLIC = "public"
    RESTRICTED = "restricted"
    CONFIDENTIAL = "confidential"


class EntityType(str, Enum):
    """Entity types in the schema."""

    CRAWL_OBSERVATION = "ss:CrawlObservation"
    ACTOR = "ss:Actor"
    COMMUNITY = "ss:Community"
    CONTENT_ITEM = "ss:ContentItem"
    INTERACTION_EVENT = "ss:InteractionEvent"
    EDGE = "ss:Edge"


class SourceInfo(BaseModel):
    """Source platform and crawl job information."""

    model_config = ConfigDict(populate_by_name=True)

    platform: str = Field(default="moltbook", description="Source platform")
    collector: str = Field(
        default="moltbook_analysis-crawler", description="Collector identifier"
    )
    collector_version: str = Field(default="0.1.0", description="Collector version")
    job_id: Optional[str] = Field(default=None, description="Crawl job identifier")
    policy: dict[str, Any] = Field(
        default_factory=lambda: {"robots_checked": True, "terms_checked": True}
    )


class Identity(BaseModel):
    """Entity identity information."""

    model_config = ConfigDict(populate_by_name=True)

    source_id: str = Field(..., description="Platform-specific identifier")
    source_kind: Optional[str] = Field(
        default=None, description="Type of source entity"
    )
    canonical_url: Optional[str] = Field(default=None, description="Canonical URL")


class Governance(BaseModel):
    """Governance and privacy controls."""

    model_config = ConfigDict(populate_by_name=True)

    access_tier: AccessTier = Field(
        default=AccessTier.PUBLIC, description="Access control tier"
    )
    pii_flags: list[str] = Field(
        default_factory=list, description="PII flags detected"
    )
    consent: Optional[str] = Field(default="unknown", description="Consent status")
    integrity_flags: list[str] = Field(
        default_factory=list, description="Data integrity flags"
    )


class VersionInfo(BaseModel):
    """Version tracking for entities."""

    model_config = ConfigDict(populate_by_name=True)

    first_seen: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="First observation time",
    )
    last_seen: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="Last observation time",
    )
    content_hash: Optional[str] = Field(
        default=None, description="Hash of current content"
    )
    supersedes_global_id: Optional[str] = Field(
        default=None, description="Previous version's global_id"
    )
    tombstone: bool = Field(default=False, description="Entity has been deleted")


class RawRef(BaseModel):
    """Reference to raw stored data."""

    model_config = ConfigDict(populate_by_name=True)

    store: str = Field(default="local", description="Storage type (local, s3, etc.)")
    path: str = Field(..., description="Path to raw data")
    line: Optional[int] = Field(default=None, description="Line number in file")
    offset: Optional[int] = Field(default=None, description="Byte offset")


class BaseSchema(BaseModel, ABC):
    """
    Base class for all Moltbook-analysis schemas.

    Provides common fields and serialization methods.
    """

    model_config = ConfigDict(
        populate_by_name=True,
        use_enum_values=True,
        json_encoders={datetime: lambda v: v.isoformat()},
    )

    # Class variable for entity type
    entity_type: ClassVar[EntityType]

    # Common fields
    context: str = Field(
        default=SchemaContext.CONTEXT_URL,
        alias="@context",
        description="JSON-LD context",
    )
    type: str = Field(alias="@type", description="Entity type")
    schema_version: str = Field(
        default=SchemaContext.SCHEMA_VERSION, description="Schema version"
    )
    global_id: str = Field(
        default_factory=generate_ulid, description="Global unique identifier (ULID)"
    )
    source: SourceInfo = Field(
        default_factory=SourceInfo, description="Source information"
    )
    observed_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="Observation timestamp",
    )

    def __init__(self, **data: Any) -> None:
        # Set type from class variable if not provided
        if "@type" not in data and "type" not in data:
            data["type"] = self.entity_type.value
        super().__init__(**data)

    def to_jsonld(self, include_context: bool = True) -> dict[str, Any]:
        """
        Serialize to JSON-LD format.

        Args:
            include_context: Include inline context in output

        Returns:
            JSON-LD compatible dictionary
        """
        data = self.model_dump(by_alias=True, exclude_none=True)

        if include_context:
            data["@context"] = SchemaContext.INLINE_CONTEXT["@context"]
        else:
            data["@context"] = SchemaContext.CONTEXT_URL

        return data

    def to_parquet_row(self) -> dict[str, Any]:
        """
        Serialize to flat dictionary for Parquet storage.

        Returns:
            Flattened dictionary suitable for Parquet
        """
        data = self.model_dump(exclude_none=True)

        # Flatten nested structures for Parquet
        flat = {
            "global_id": data["global_id"],
            "schema_version": data["schema_version"],
            "entity_type": data.get("type", self.entity_type.value),
            "observed_at": data["observed_at"],
            "source_platform": data.get("source", {}).get("platform"),
            "source_job_id": data.get("source", {}).get("job_id"),
        }

        # Add type-specific fields (implemented by subclasses)
        flat.update(self._get_parquet_fields())

        return flat

    @abstractmethod
    def _get_parquet_fields(self) -> dict[str, Any]:
        """Get type-specific fields for Parquet serialization."""
        ...

    @classmethod
    def from_jsonld(cls, data: dict[str, Any]) -> "BaseSchema":
        """
        Deserialize from JSON-LD format.

        Args:
            data: JSON-LD dictionary

        Returns:
            Schema instance
        """
        # Remove context for Pydantic parsing
        data = {k: v for k, v in data.items() if k != "@context"}
        return cls(**data)
