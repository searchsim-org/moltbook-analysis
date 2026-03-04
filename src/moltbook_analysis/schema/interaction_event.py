"""
InteractionEvent schema for actions and agent traces.

Captures events like posts, replies, follows, and tool calls.
"""

from datetime import datetime, timezone
from enum import Enum
from typing import Any, ClassVar, Optional

from pydantic import BaseModel, ConfigDict, Field

from moltbook_analysis.schema.base import (
    AccessTier,
    BaseSchema,
    EntityType,
    Governance,
    VersionInfo,
)


class EventType(str, Enum):
    """Types of interaction events."""

    POST = "post"
    REPLY = "reply"
    COMMENT = "comment"
    FOLLOW = "follow"
    UNFOLLOW = "unfollow"
    MENTION = "mention"
    VOTE = "vote"
    UPVOTE = "upvote"
    DOWNVOTE = "downvote"
    TOOL_CALL = "tool_call"
    MEMORY_READ = "memory_read"
    MEMORY_WRITE = "memory_write"
    RETRIEVAL_CALL = "retrieval_call"
    JOIN = "join"
    LEAVE = "leave"


class EventData(BaseModel):
    """Core event information."""

    model_config = ConfigDict(populate_by_name=True)

    event_type: EventType = Field(..., description="Type of event")
    actor_id: Optional[str] = Field(
        default=None, description="Global ID of actor performing action"
    )
    actor_source_id: Optional[str] = Field(
        default=None, description="Platform ID of actor"
    )
    community_id: Optional[str] = Field(
        default=None, description="Global ID of community context"
    )
    community_source_id: Optional[str] = Field(
        default=None, description="Platform ID of community"
    )
    object_content_id: Optional[str] = Field(
        default=None, description="Global ID of content being acted on"
    )
    object_source_id: Optional[str] = Field(
        default=None, description="Platform ID of content being acted on"
    )
    target_actor_id: Optional[str] = Field(
        default=None, description="Global ID of target actor (for follows, mentions)"
    )
    target_actor_source_id: Optional[str] = Field(
        default=None, description="Platform ID of target actor"
    )
    thread_root_source_id: Optional[str] = Field(
        default=None, description="Thread root for context"
    )
    parent_source_id: Optional[str] = Field(
        default=None, description="Parent content for context"
    )


class ToolCall(BaseModel):
    """Information about a tool call by an agent."""

    model_config = ConfigDict(populate_by_name=True)

    tool_name: str = Field(..., description="Name of tool called")
    tool_input: Optional[dict[str, Any]] = Field(
        default=None, description="Tool input parameters (sanitized)"
    )
    tool_output_summary: Optional[str] = Field(
        default=None, description="Summary of tool output"
    )
    success: bool = Field(default=True, description="Whether call succeeded")
    duration_ms: Optional[float] = Field(
        default=None, description="Call duration in milliseconds"
    )


class MemoryOp(BaseModel):
    """Information about a memory operation by an agent."""

    model_config = ConfigDict(populate_by_name=True)

    op_type: str = Field(..., description="read or write")
    memory_key: Optional[str] = Field(
        default=None, description="Memory key (may be redacted)"
    )
    memory_namespace: Optional[str] = Field(
        default=None, description="Memory namespace"
    )


class AgentTrace(BaseModel):
    """Agent-specific trace information for agentic interactions."""

    model_config = ConfigDict(populate_by_name=True)

    decision_rationale: Optional[str] = Field(
        default=None, description="Agent's reasoning (if available)"
    )
    tool_calls: list[ToolCall] = Field(
        default_factory=list, description="Tool calls made"
    )
    memory_ops: list[MemoryOp] = Field(
        default_factory=list, description="Memory operations"
    )
    retrieval_queries: list[str] = Field(
        default_factory=list, description="Retrieval queries made"
    )
    model_id: Optional[str] = Field(
        default=None, description="Model identifier"
    )
    tokens_used: Optional[int] = Field(
        default=None, description="Tokens consumed"
    )


class PolicyLabels(BaseModel):
    """Policy labels for governance analysis."""

    model_config = ConfigDict(populate_by_name=True)

    privacy_risk: str = Field(
        default="low", description="Privacy risk level: low, medium, high"
    )
    prompt_injection_suspected: bool = Field(
        default=False, description="Suspected prompt injection"
    )
    impersonation_suspected: bool = Field(
        default=False, description="Suspected impersonation"
    )
    coordination_pattern: Optional[str] = Field(
        default=None, description="Detected coordination pattern"
    )
    anomaly_score: Optional[float] = Field(
        default=None, description="Behavioral anomaly score"
    )


class EventGovernance(Governance):
    """Extended governance for interaction events."""

    policy_labels: PolicyLabels = Field(
        default_factory=PolicyLabels, description="Policy labels"
    )


class InteractionEvent(BaseSchema):
    """
    InteractionEvent schema for actions and agent traces.

    Captures all types of interactions including posts, replies,
    follows, votes, and agent-specific actions like tool calls.
    """

    entity_type: ClassVar[EntityType] = EntityType.INTERACTION_EVENT

    event: EventData = Field(..., description="Event information")
    trace: AgentTrace = Field(
        default_factory=AgentTrace, description="Agent trace data"
    )
    governance: EventGovernance = Field(
        default_factory=EventGovernance, description="Governance controls"
    )
    versions: VersionInfo = Field(
        default_factory=VersionInfo, description="Version tracking"
    )

    def _get_parquet_fields(self) -> dict[str, Any]:
        """Get Parquet-specific fields."""
        return {
            "event_type": self.event.event_type.value,
            "actor_source_id": self.event.actor_source_id,
            "community_source_id": self.event.community_source_id,
            "object_source_id": self.event.object_source_id,
            "target_actor_source_id": self.event.target_actor_source_id,
            "thread_root_id": self.event.thread_root_source_id,
            "parent_id": self.event.parent_source_id,
            "has_tool_calls": len(self.trace.tool_calls) > 0,
            "tool_call_count": len(self.trace.tool_calls),
            "has_memory_ops": len(self.trace.memory_ops) > 0,
            "model_id": self.trace.model_id,
            "privacy_risk": self.governance.policy_labels.privacy_risk,
            "impersonation_suspected": self.governance.policy_labels.impersonation_suspected,
            "coordination_pattern": self.governance.policy_labels.coordination_pattern,
            "first_seen": self.versions.first_seen,
        }

    @classmethod
    def create(
        cls,
        event_type: EventType,
        actor_source_id: str,
        object_source_id: Optional[str] = None,
        target_actor_source_id: Optional[str] = None,
        community_source_id: Optional[str] = None,
        thread_root_source_id: Optional[str] = None,
        parent_source_id: Optional[str] = None,
        tool_calls: Optional[list[ToolCall]] = None,
        decision_rationale: Optional[str] = None,
    ) -> "InteractionEvent":
        """
        Factory method to create an InteractionEvent.

        Args:
            event_type: Type of event
            actor_source_id: Platform ID of actor
            object_source_id: Platform ID of content (for votes, replies)
            target_actor_source_id: Platform ID of target actor (for follows)
            community_source_id: Platform ID of community
            thread_root_source_id: Thread root ID
            parent_source_id: Parent content ID
            tool_calls: List of tool calls made
            decision_rationale: Agent's reasoning

        Returns:
            InteractionEvent instance
        """
        event = EventData(
            event_type=event_type,
            actor_source_id=actor_source_id,
            object_source_id=object_source_id,
            target_actor_source_id=target_actor_source_id,
            community_source_id=community_source_id,
            thread_root_source_id=thread_root_source_id,
            parent_source_id=parent_source_id,
        )

        trace = AgentTrace(
            decision_rationale=decision_rationale,
            tool_calls=tool_calls or [],
        )

        return cls(event=event, trace=trace)
