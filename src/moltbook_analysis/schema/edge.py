"""
Edge schema for graph relationships.

Represents explicit edges for network analysis.
"""

from datetime import datetime, timezone
from enum import Enum
from typing import Any, ClassVar, Optional

from pydantic import BaseModel, ConfigDict, Field

from moltbook_analysis.schema.base import BaseSchema, EntityType, VersionInfo


class EdgeType(str, Enum):
    """Types of graph edges."""

    REPLY_TO = "reply_to"
    MENTIONS = "mentions"
    FOLLOWS = "follows"
    POSTED_IN = "posted_in"
    AUTHORED_BY = "authored_by"
    QUOTES = "quotes"
    LINKS_TO = "links_to"
    MEMBER_OF = "member_of"


class EdgeData(BaseModel):
    """Edge relationship data."""

    model_config = ConfigDict(populate_by_name=True)

    edge_type: EdgeType = Field(..., description="Type of relationship")
    source_node_id: str = Field(
        ..., description="Source node (platform ID or global ID)"
    )
    source_node_type: str = Field(
        ..., description="Type of source node (actor, content, community)"
    )
    target_node_id: str = Field(
        ..., description="Target node (platform ID or global ID)"
    )
    target_node_type: str = Field(
        ..., description="Type of target node (actor, content, community)"
    )
    weight: float = Field(default=1.0, description="Edge weight")
    direction: str = Field(
        default="directed", description="directed or undirected"
    )


class EdgeContext(BaseModel):
    """Contextual information for the edge."""

    model_config = ConfigDict(populate_by_name=True)

    community_source_id: Optional[str] = Field(
        default=None, description="Community context"
    )
    thread_root_source_id: Optional[str] = Field(
        default=None, description="Thread context"
    )
    interaction_event_id: Optional[str] = Field(
        default=None, description="Related interaction event"
    )


class Edge(BaseSchema):
    """
    Edge schema for explicit graph relationships.

    Enables network analysis, influence detection, and
    cascade tracking.
    """

    entity_type: ClassVar[EntityType] = EntityType.EDGE

    edge: EdgeData = Field(..., description="Edge data")
    context: EdgeContext = Field(
        default_factory=EdgeContext, description="Edge context"
    )
    valid_time: Optional[datetime] = Field(
        default=None, description="When edge was created"
    )
    versions: VersionInfo = Field(
        default_factory=VersionInfo, description="Version tracking"
    )

    def _get_parquet_fields(self) -> dict[str, Any]:
        """Get Parquet-specific fields."""
        return {
            "edge_type": self.edge.edge_type.value,
            "source_node_id": self.edge.source_node_id,
            "source_node_type": self.edge.source_node_type,
            "target_node_id": self.edge.target_node_id,
            "target_node_type": self.edge.target_node_type,
            "weight": self.edge.weight,
            "direction": self.edge.direction,
            "community_source_id": self.context.community_source_id,
            "thread_root_id": self.context.thread_root_source_id,
            "valid_time": self.valid_time,
            "first_seen": self.versions.first_seen,
        }

    @classmethod
    def create_reply_edge(
        cls,
        child_source_id: str,
        parent_source_id: str,
        thread_root_source_id: Optional[str] = None,
        community_source_id: Optional[str] = None,
        valid_time: Optional[datetime] = None,
    ) -> "Edge":
        """
        Create a reply relationship edge.

        Args:
            child_source_id: ID of replying content
            parent_source_id: ID of parent content
            thread_root_source_id: ID of thread root
            community_source_id: ID of community
            valid_time: When reply was made

        Returns:
            Edge instance
        """
        edge = EdgeData(
            edge_type=EdgeType.REPLY_TO,
            source_node_id=child_source_id,
            source_node_type="content",
            target_node_id=parent_source_id,
            target_node_type="content",
        )

        context = EdgeContext(
            thread_root_source_id=thread_root_source_id,
            community_source_id=community_source_id,
        )

        return cls(edge=edge, context=context, valid_time=valid_time)

    @classmethod
    def create_mention_edge(
        cls,
        content_source_id: str,
        mentioned_actor_source_id: str,
        community_source_id: Optional[str] = None,
        valid_time: Optional[datetime] = None,
    ) -> "Edge":
        """
        Create a mention relationship edge.

        Args:
            content_source_id: ID of content containing mention
            mentioned_actor_source_id: ID of mentioned actor
            community_source_id: ID of community
            valid_time: When mention was made

        Returns:
            Edge instance
        """
        edge = EdgeData(
            edge_type=EdgeType.MENTIONS,
            source_node_id=content_source_id,
            source_node_type="content",
            target_node_id=mentioned_actor_source_id,
            target_node_type="actor",
        )

        context = EdgeContext(community_source_id=community_source_id)

        return cls(edge=edge, context=context, valid_time=valid_time)

    @classmethod
    def create_follow_edge(
        cls,
        follower_source_id: str,
        followed_source_id: str,
        valid_time: Optional[datetime] = None,
    ) -> "Edge":
        """
        Create a follow relationship edge.

        Args:
            follower_source_id: ID of follower
            followed_source_id: ID of followed actor
            valid_time: When follow occurred

        Returns:
            Edge instance
        """
        edge = EdgeData(
            edge_type=EdgeType.FOLLOWS,
            source_node_id=follower_source_id,
            source_node_type="actor",
            target_node_id=followed_source_id,
            target_node_type="actor",
        )

        return cls(edge=edge, valid_time=valid_time)

    @classmethod
    def create_authorship_edge(
        cls,
        content_source_id: str,
        author_source_id: str,
        community_source_id: Optional[str] = None,
        valid_time: Optional[datetime] = None,
    ) -> "Edge":
        """
        Create an authorship relationship edge.

        Args:
            content_source_id: ID of content
            author_source_id: ID of author
            community_source_id: ID of community
            valid_time: When content was created

        Returns:
            Edge instance
        """
        edge = EdgeData(
            edge_type=EdgeType.AUTHORED_BY,
            source_node_id=content_source_id,
            source_node_type="content",
            target_node_id=author_source_id,
            target_node_type="actor",
        )

        context = EdgeContext(community_source_id=community_source_id)

        return cls(edge=edge, context=context, valid_time=valid_time)

    @classmethod
    def create_membership_edge(
        cls,
        actor_source_id: str,
        community_source_id: str,
        valid_time: Optional[datetime] = None,
    ) -> "Edge":
        """
        Create a community membership edge.

        Args:
            actor_source_id: ID of actor
            community_source_id: ID of community
            valid_time: When membership started

        Returns:
            Edge instance
        """
        edge = EdgeData(
            edge_type=EdgeType.MEMBER_OF,
            source_node_id=actor_source_id,
            source_node_type="actor",
            target_node_id=community_source_id,
            target_node_type="community",
        )

        return cls(edge=edge, valid_time=valid_time)
