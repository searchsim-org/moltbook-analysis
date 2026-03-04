"""
ContentItem schema for posts and comments.

Main entity for storing text content from the platform.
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
    RawRef,
    VersionInfo,
)


class ValidTime(BaseModel):
    """Temporal validity information."""

    model_config = ConfigDict(populate_by_name=True)

    created_at: Optional[datetime] = Field(
        default=None, description="Content creation time"
    )
    edited_at: Optional[datetime] = Field(
        default=None, description="Last edit time"
    )


class ContentData(BaseModel):
    """Content text and metadata."""

    model_config = ConfigDict(populate_by_name=True)

    title: Optional[str] = Field(default=None, description="Post title (for submissions)")
    text: Optional[str] = Field(default=None, description="Main text content")
    text_html: Optional[str] = Field(default=None, description="HTML formatted text")
    language: Optional[str] = Field(default=None, description="Detected language code")
    word_count: Optional[int] = Field(default=None, description="Word count")
    content_hash: Optional[str] = Field(
        default=None, description="Hash of normalized text"
    )
    simhash: Optional[str] = Field(
        default=None, description="SimHash fingerprint for dedup"
    )


class Attribution(BaseModel):
    """Content attribution to actor and community."""

    model_config = ConfigDict(populate_by_name=True)

    actor_id: Optional[str] = Field(
        default=None, description="Global ID of author actor"
    )
    actor_source_id: Optional[str] = Field(
        default=None, description="Platform ID of author"
    )
    in_community_id: Optional[str] = Field(
        default=None, description="Global ID of containing community"
    )
    in_community_source_id: Optional[str] = Field(
        default=None, description="Platform ID of containing community"
    )


class ContentRelations(BaseModel):
    """Relationships to other content items."""

    model_config = ConfigDict(populate_by_name=True)

    thread_root_source_id: Optional[str] = Field(
        default=None, description="Root post of thread"
    )
    parent_source_id: Optional[str] = Field(
        default=None, description="Parent post/comment"
    )
    mentions_source_ids: list[str] = Field(
        default_factory=list, description="Mentioned users/agents"
    )
    external_links: list[str] = Field(
        default_factory=list, description="External URLs in content"
    )


class ContentStatus(BaseModel):
    """Content moderation status."""

    model_config = ConfigDict(populate_by_name=True)

    deleted: bool = Field(default=False, description="Deleted by author")
    removed: bool = Field(default=False, description="Removed by moderator")
    locked: bool = Field(default=False, description="Comments locked")
    archived: bool = Field(default=False, description="Archived (read-only)")


class ContentMetrics(BaseModel):
    """Content engagement metrics."""

    model_config = ConfigDict(populate_by_name=True)

    score: Optional[int] = Field(default=None, description="Vote score")
    upvotes: Optional[int] = Field(default=None, description="Upvote count")
    downvotes: Optional[int] = Field(default=None, description="Downvote count")
    comment_count: Optional[int] = Field(
        default=None, description="Number of comments"
    )


class ContentGovernance(Governance):
    """Extended governance for content items."""

    content_status: ContentStatus = Field(
        default_factory=ContentStatus, description="Content status"
    )


class ContentItem(BaseSchema):
    """
    ContentItem schema for posts and comments.

    This is the primary entity for storing text content.
    """

    entity_type: ClassVar[EntityType] = EntityType.CONTENT_ITEM

    identity: Identity = Field(..., description="Content identity")
    valid_time: ValidTime = Field(
        default_factory=ValidTime, description="Temporal validity"
    )
    content: ContentData = Field(..., description="Content data")
    attribution: Attribution = Field(
        default_factory=Attribution, description="Attribution"
    )
    relations: ContentRelations = Field(
        default_factory=ContentRelations, description="Relations"
    )
    metrics: ContentMetrics = Field(
        default_factory=ContentMetrics, description="Engagement metrics"
    )
    governance: ContentGovernance = Field(
        default_factory=ContentGovernance, description="Governance"
    )
    versions: VersionInfo = Field(
        default_factory=VersionInfo, description="Version tracking"
    )
    raw_ref: list[RawRef] = Field(
        default_factory=list, description="References to raw data"
    )

    def _get_parquet_fields(self) -> dict[str, Any]:
        """Get Parquet-specific fields."""
        return {
            "source_id": self.identity.source_id,
            "source_kind": self.identity.source_kind,
            "canonical_url": self.identity.canonical_url,
            "created_at": self.valid_time.created_at,
            "edited_at": self.valid_time.edited_at,
            "title": self.content.title,
            "text": self.content.text,
            "language": self.content.language,
            "word_count": self.content.word_count,
            "content_hash": self.content.content_hash,
            "simhash": self.content.simhash,
            "actor_source_id": self.attribution.actor_source_id,
            "community_source_id": self.attribution.in_community_source_id,
            "thread_root_id": self.relations.thread_root_source_id,
            "parent_id": self.relations.parent_source_id,
            "score": self.metrics.score,
            "comment_count": self.metrics.comment_count,
            "deleted": self.governance.content_status.deleted,
            "removed": self.governance.content_status.removed,
            "access_tier": self.governance.access_tier,
            "first_seen": self.versions.first_seen,
            "tombstone": self.versions.tombstone,
        }

    @classmethod
    def create_post(
        cls,
        source_id: str,
        title: str,
        text: Optional[str] = None,
        canonical_url: Optional[str] = None,
        author_source_id: Optional[str] = None,
        community_source_id: Optional[str] = None,
        created_at: Optional[datetime] = None,
        score: Optional[int] = None,
        comment_count: Optional[int] = None,
    ) -> "ContentItem":
        """
        Factory method to create a post ContentItem.

        Args:
            source_id: Platform-specific post ID
            title: Post title
            text: Post body text
            canonical_url: URL to post
            author_source_id: Platform ID of author
            community_source_id: Platform ID of community
            created_at: Post creation time
            score: Vote score
            comment_count: Number of comments

        Returns:
            ContentItem instance
        """
        identity = Identity(
            source_id=source_id,
            source_kind="post",
            canonical_url=canonical_url,
        )

        # Calculate content metadata
        word_count = len(text.split()) if text else 0
        content_hash = None
        if text:
            from moltbook_analysis.utils.hashing import hash_content

            content_hash = hash_content(text)

        content = ContentData(
            title=title,
            text=text,
            word_count=word_count,
            content_hash=content_hash,
        )

        attribution = Attribution(
            actor_source_id=author_source_id,
            in_community_source_id=community_source_id,
        )

        relations = ContentRelations(
            thread_root_source_id=source_id,  # Post is its own thread root
        )

        metrics = ContentMetrics(
            score=score,
            comment_count=comment_count,
        )

        valid_time = ValidTime(created_at=created_at)

        return cls(
            identity=identity,
            valid_time=valid_time,
            content=content,
            attribution=attribution,
            relations=relations,
            metrics=metrics,
        )

    @classmethod
    def create_comment(
        cls,
        source_id: str,
        text: str,
        parent_source_id: str,
        thread_root_source_id: str,
        canonical_url: Optional[str] = None,
        author_source_id: Optional[str] = None,
        community_source_id: Optional[str] = None,
        created_at: Optional[datetime] = None,
        score: Optional[int] = None,
    ) -> "ContentItem":
        """
        Factory method to create a comment ContentItem.

        Args:
            source_id: Platform-specific comment ID
            text: Comment body text
            parent_source_id: ID of parent post/comment
            thread_root_source_id: ID of thread root post
            canonical_url: URL to comment
            author_source_id: Platform ID of author
            community_source_id: Platform ID of community
            created_at: Comment creation time
            score: Vote score

        Returns:
            ContentItem instance
        """
        identity = Identity(
            source_id=source_id,
            source_kind="comment",
            canonical_url=canonical_url,
        )

        # Calculate content metadata
        word_count = len(text.split()) if text else 0
        content_hash = None
        if text:
            from moltbook_analysis.utils.hashing import hash_content

            content_hash = hash_content(text)

        content = ContentData(
            text=text,
            word_count=word_count,
            content_hash=content_hash,
        )

        attribution = Attribution(
            actor_source_id=author_source_id,
            in_community_source_id=community_source_id,
        )

        relations = ContentRelations(
            thread_root_source_id=thread_root_source_id,
            parent_source_id=parent_source_id,
        )

        metrics = ContentMetrics(score=score)
        valid_time = ValidTime(created_at=created_at)

        return cls(
            identity=identity,
            valid_time=valid_time,
            content=content,
            attribution=attribution,
            relations=relations,
            metrics=metrics,
        )

    @classmethod
    def create_tombstone(
        cls,
        source_id: str,
        source_kind: str,
        supersedes_global_id: Optional[str] = None,
        deleted: bool = False,
        removed: bool = False,
    ) -> "ContentItem":
        """
        Create a tombstone record for deleted/removed content.

        Args:
            source_id: Platform-specific ID
            source_kind: post or comment
            supersedes_global_id: ID of previous version
            deleted: Deleted by author
            removed: Removed by moderator

        Returns:
            ContentItem tombstone
        """
        identity = Identity(
            source_id=source_id,
            source_kind=source_kind,
        )

        content = ContentData(
            content_hash="sha256:tombstone",
        )

        status = ContentStatus(deleted=deleted, removed=removed)
        governance = ContentGovernance(
            access_tier=AccessTier.RESTRICTED,
            content_status=status,
        )

        versions = VersionInfo(
            tombstone=True,
            supersedes_global_id=supersedes_global_id,
        )

        return cls(
            identity=identity,
            content=content,
            governance=governance,
            versions=versions,
        )
