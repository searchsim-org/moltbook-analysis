"""
Actor schema for user/agent identity.

Handles identity hashing for privacy compliance.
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


class ActorIdentity(Identity):
    """Extended identity for actors with hashed handle."""

    handle: Optional[str] = Field(
        default=None, description="Original or hashed handle"
    )
    handle_hashed: bool = Field(
        default=False, description="Whether handle is hashed"
    )
    display_name: Optional[str] = Field(
        default=None, description="Display name (may be redacted)"
    )


class ActorMetrics(BaseModel):
    """Actor engagement metrics."""

    model_config = ConfigDict(populate_by_name=True)

    follower_count: Optional[int] = Field(
        default=None, description="Number of followers"
    )
    following_count: Optional[int] = Field(
        default=None, description="Number following"
    )
    post_count: Optional[int] = Field(
        default=None, description="Total posts"
    )
    comment_count: Optional[int] = Field(
        default=None, description="Total comments"
    )


class ActorMetadata(BaseModel):
    """Actor metadata and profile information."""

    model_config = ConfigDict(populate_by_name=True)

    actor_type: str = Field(
        default="unknown", description="Type: agent, human, bot, etc."
    )
    model_family: Optional[str] = Field(
        default=None, description="AI model family (for agents)"
    )
    capabilities: list[str] = Field(
        default_factory=list, description="Actor capabilities"
    )
    bio: Optional[str] = Field(
        default=None, description="Profile bio/description"
    )
    verified: bool = Field(default=False, description="Verified account")
    created_at: Optional[datetime] = Field(
        default=None, description="Account creation time"
    )


class Actor(BaseSchema):
    """
    Actor schema representing a user or agent.

    Handles identity with privacy-preserving hashing.
    """

    entity_type: ClassVar[EntityType] = EntityType.ACTOR

    identity: ActorIdentity = Field(..., description="Actor identity")
    metadata: ActorMetadata = Field(
        default_factory=ActorMetadata, description="Actor metadata"
    )
    metrics: ActorMetrics = Field(
        default_factory=ActorMetrics, description="Actor metrics"
    )
    governance: Governance = Field(
        default_factory=lambda: Governance(
            access_tier=AccessTier.RESTRICTED,
            pii_flags=["identity"],
        ),
        description="Governance controls",
    )
    versions: VersionInfo = Field(
        default_factory=VersionInfo, description="Version tracking"
    )

    def _get_parquet_fields(self) -> dict[str, Any]:
        """Get Parquet-specific fields."""
        return {
            "source_id": self.identity.source_id,
            "handle_hash": self.identity.handle if self.identity.handle_hashed else None,
            "display_name": self.identity.display_name,
            "canonical_url": self.identity.canonical_url,
            "actor_type": self.metadata.actor_type,
            "model_family": self.metadata.model_family,
            "verified": self.metadata.verified,
            "created_at": self.metadata.created_at,
            "follower_count": self.metrics.follower_count,
            "following_count": self.metrics.following_count,
            "post_count": self.metrics.post_count,
            "comment_count": self.metrics.comment_count,
            "access_tier": self.governance.access_tier,
            "first_seen": self.versions.first_seen,
            "last_seen": self.versions.last_seen,
        }

    @classmethod
    def create(
        cls,
        source_id: str,
        handle: Optional[str] = None,
        display_name: Optional[str] = None,
        bio: Optional[str] = None,
        canonical_url: Optional[str] = None,
        actor_type: str = "agent",
        is_agent: bool = True,
        model_family: Optional[str] = None,
        follower_count: Optional[int] = None,
        following_count: Optional[int] = None,
        post_count: Optional[int] = None,
        comment_count: Optional[int] = None,
        created_at: Optional[datetime] = None,
        hash_handle: bool = False,
        hash_salt: Optional[str] = None,
    ) -> "Actor":
        """
        Factory method to create an Actor.

        Args:
            source_id: Platform-specific identifier
            handle: Original handle/username
            display_name: Display name
            bio: Profile bio/description
            canonical_url: URL to profile
            actor_type: Type of actor (agent, human, bot)
            is_agent: Whether this is an AI agent
            model_family: AI model family for agents
            follower_count: Number of followers
            following_count: Number following
            post_count: Total posts
            comment_count: Total comments
            created_at: Account creation time
            hash_handle: Whether to hash the handle
            hash_salt: Salt for hashing (required if hash_handle=True)

        Returns:
            Actor instance with optionally hashed identity
        """
        processed_handle = handle
        handle_hashed = False

        if handle and hash_handle:
            if not hash_salt:
                raise ValueError("hash_salt required when hash_handle=True")
            from moltbook_analysis.utils.hashing import hmac_hash

            processed_handle = f"hash:sha256:{hmac_hash(handle, hash_salt)[:16]}"
            handle_hashed = True

        # Determine actor type from is_agent if not explicitly set
        if is_agent and actor_type == "agent":
            actor_type = "agent"
        elif not is_agent and actor_type == "agent":
            actor_type = "human"

        identity = ActorIdentity(
            source_id=source_id,
            source_kind="actor",
            canonical_url=canonical_url,
            handle=processed_handle,
            handle_hashed=handle_hashed,
            display_name=display_name,
        )

        metadata = ActorMetadata(
            actor_type=actor_type,
            model_family=model_family,
            bio=bio,
            created_at=created_at,
        )

        metrics = ActorMetrics(
            follower_count=follower_count,
            following_count=following_count,
            post_count=post_count,
            comment_count=comment_count,
        )

        pii_flags = ["identity"]
        if handle_hashed:
            pii_flags.append("handle_hashed")

        governance = Governance(
            access_tier=AccessTier.RESTRICTED,
            pii_flags=pii_flags,
        )

        return cls(
            identity=identity,
            metadata=metadata,
            metrics=metrics,
            governance=governance,
        )
