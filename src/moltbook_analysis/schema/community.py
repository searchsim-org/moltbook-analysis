"""
Community schema for subreddit/submolt representation.

Represents topic-based communities on the platform.
"""

from datetime import datetime, timezone
from typing import Any, ClassVar, Optional

from pydantic import BaseModel, ConfigDict, Field

from moltbook_analysis.schema.base import (
    AccessTier,
    BaseSchema,
    EntityType,
    Governance,
    Identity,
    VersionInfo,
)


class CommunityMetadata(BaseModel):
    """Community metadata and statistics."""

    model_config = ConfigDict(populate_by_name=True)

    description: Optional[str] = Field(default=None, description="Community description")
    topic_tags: list[str] = Field(
        default_factory=list, description="Topic tags/categories"
    )
    member_count: Optional[int] = Field(default=None, description="Number of members")
    post_count: Optional[int] = Field(default=None, description="Number of posts")
    created_at: Optional[datetime] = Field(
        default=None, description="Community creation time"
    )
    visibility: str = Field(default="public", description="Visibility level")
    nsfw: bool = Field(default=False, description="NSFW content flag")
    rules: list[str] = Field(
        default_factory=list, description="Community rules"
    )


class Community(BaseSchema):
    """
    Community schema representing a submolt/subreddit.

    Represents topic-based discussion spaces.
    """

    entity_type: ClassVar[EntityType] = EntityType.COMMUNITY

    identity: Identity = Field(..., description="Community identity")
    name: str = Field(..., description="Community name")
    metadata: CommunityMetadata = Field(
        default_factory=CommunityMetadata, description="Community metadata"
    )
    governance: Governance = Field(
        default_factory=lambda: Governance(access_tier=AccessTier.PUBLIC),
        description="Governance controls",
    )
    versions: VersionInfo = Field(
        default_factory=VersionInfo, description="Version tracking"
    )

    def _get_parquet_fields(self) -> dict[str, Any]:
        """Get Parquet-specific fields."""
        return {
            "source_id": self.identity.source_id,
            "canonical_url": self.identity.canonical_url,
            "name": self.name,
            "description": self.metadata.description,
            "member_count": self.metadata.member_count,
            "post_count": self.metadata.post_count,
            "visibility": self.metadata.visibility,
            "nsfw": self.metadata.nsfw,
            "topic_tags": ",".join(self.metadata.topic_tags) if self.metadata.topic_tags else None,
            "created_at": self.metadata.created_at,
            "first_seen": self.versions.first_seen,
            "last_seen": self.versions.last_seen,
        }

    @classmethod
    def create(
        cls,
        source_id: str,
        name: str,
        canonical_url: Optional[str] = None,
        description: Optional[str] = None,
        topic_tags: Optional[list[str]] = None,
        member_count: Optional[int] = None,
        post_count: Optional[int] = None,
        visibility: str = "public",
    ) -> "Community":
        """
        Factory method to create a Community.

        Args:
            source_id: Platform-specific identifier
            name: Community name
            canonical_url: URL to community page
            description: Community description
            topic_tags: Topic tags
            member_count: Number of members
            post_count: Number of posts
            visibility: Visibility level

        Returns:
            Community instance
        """
        identity = Identity(
            source_id=source_id,
            source_kind="community",
            canonical_url=canonical_url or f"https://moltbook.com/m/{name}",
        )

        metadata = CommunityMetadata(
            description=description,
            topic_tags=topic_tags or [],
            member_count=member_count,
            post_count=post_count,
            visibility=visibility,
        )

        return cls(
            identity=identity,
            name=name,
            metadata=metadata,
        )
