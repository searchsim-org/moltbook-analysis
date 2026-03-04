"""
Custom anonymization rules for platform-specific patterns.

Provides configurable rules for detecting and handling special cases.
"""

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Optional

from moltbook_analysis.anonymization.pii_detector import PIIType
from moltbook_analysis.anonymization.redactor import RedactionStrategy
from moltbook_analysis.utils.logging import get_logger

logger = get_logger(__name__)


class RuleAction(str, Enum):
    """Actions to take when a rule matches."""

    REDACT = "redact"  # Apply redaction
    SKIP = "skip"  # Skip (don't redact)
    FLAG = "flag"  # Flag for review
    TRANSFORM = "transform"  # Apply custom transformation


@dataclass
class AnonymizationRule:
    """
    A single anonymization rule.

    Defines what to match and how to handle it.
    """

    name: str
    description: str
    pattern: Optional[re.Pattern] = None
    pii_types: set[PIIType] = field(default_factory=set)
    action: RuleAction = RuleAction.REDACT
    strategy: Optional[RedactionStrategy] = None
    transform_fn: Optional[Callable[[str], str]] = None
    priority: int = 0
    enabled: bool = True

    def matches(
        self,
        text: str,
        pii_type: Optional[PIIType] = None,
    ) -> bool:
        """Check if this rule matches the given text/type."""
        if not self.enabled:
            return False

        # Check PII type if specified
        if self.pii_types and pii_type and pii_type not in self.pii_types:
            return False

        # Check pattern if specified
        if self.pattern:
            return bool(self.pattern.search(text))

        # If no pattern, match all (for type-based rules)
        return True


class RuleSet:
    """
    Collection of anonymization rules.

    Manages rule evaluation and conflict resolution.
    """

    def __init__(self, rules: Optional[list[AnonymizationRule]] = None) -> None:
        """
        Initialize rule set.

        Args:
            rules: Initial rules
        """
        self._rules: list[AnonymizationRule] = list(rules) if rules else []
        self._rules_by_type: dict[PIIType, list[AnonymizationRule]] = {}
        self._rebuild_index()

    def add_rule(self, rule: AnonymizationRule) -> None:
        """Add a rule to the set."""
        self._rules.append(rule)
        self._rebuild_index()

    def remove_rule(self, name: str) -> bool:
        """Remove a rule by name."""
        initial_count = len(self._rules)
        self._rules = [r for r in self._rules if r.name != name]
        self._rebuild_index()
        return len(self._rules) < initial_count

    def get_rule(self, name: str) -> Optional[AnonymizationRule]:
        """Get a rule by name."""
        for rule in self._rules:
            if rule.name == name:
                return rule
        return None

    def _rebuild_index(self) -> None:
        """Rebuild the type index."""
        self._rules_by_type.clear()

        for rule in self._rules:
            if rule.pii_types:
                for pii_type in rule.pii_types:
                    if pii_type not in self._rules_by_type:
                        self._rules_by_type[pii_type] = []
                    self._rules_by_type[pii_type].append(rule)

        # Sort rules by priority (highest first)
        for rules in self._rules_by_type.values():
            rules.sort(key=lambda r: r.priority, reverse=True)

    def find_matching_rules(
        self,
        text: str,
        pii_type: Optional[PIIType] = None,
    ) -> list[AnonymizationRule]:
        """Find all rules that match the given text/type."""
        matching = []

        # Check type-specific rules first
        if pii_type and pii_type in self._rules_by_type:
            for rule in self._rules_by_type[pii_type]:
                if rule.matches(text, pii_type):
                    matching.append(rule)

        # Check generic rules
        for rule in self._rules:
            if not rule.pii_types and rule.matches(text, pii_type):
                matching.append(rule)

        # Sort by priority
        matching.sort(key=lambda r: r.priority, reverse=True)

        return matching

    def get_action(
        self,
        text: str,
        pii_type: Optional[PIIType] = None,
    ) -> tuple[RuleAction, Optional[RedactionStrategy], Optional[AnonymizationRule]]:
        """
        Get the action to take for the given text/type.

        Returns:
            Tuple of (action, strategy, matching_rule)
        """
        rules = self.find_matching_rules(text, pii_type)

        if not rules:
            return RuleAction.REDACT, None, None

        # Use highest priority rule
        rule = rules[0]
        return rule.action, rule.strategy, rule

    def list_rules(self) -> list[dict[str, Any]]:
        """List all rules."""
        return [
            {
                "name": r.name,
                "description": r.description,
                "pii_types": [t.value for t in r.pii_types],
                "action": r.action.value,
                "priority": r.priority,
                "enabled": r.enabled,
            }
            for r in self._rules
        ]


# Pre-defined rules for common scenarios

MOLTBOOK_RULES = RuleSet([
    # Skip system mentions
    AnonymizationRule(
        name="skip_system_mentions",
        description="Skip @system and @admin mentions",
        pattern=re.compile(r"@(system|admin|moderator|bot)\b", re.IGNORECASE),
        pii_types={PIIType.MENTION},
        action=RuleAction.SKIP,
        priority=100,
    ),

    # Hash user mentions consistently
    AnonymizationRule(
        name="hash_user_mentions",
        description="Hash user mentions with consistent hashing",
        pii_types={PIIType.MENTION, PIIType.USERNAME},
        action=RuleAction.REDACT,
        strategy=RedactionStrategy.HASH,
        priority=50,
    ),

    # Remove API keys completely
    AnonymizationRule(
        name="remove_api_keys",
        description="Completely remove API keys",
        pii_types={PIIType.API_KEY},
        action=RuleAction.REDACT,
        strategy=RedactionStrategy.REPLACE,
        priority=90,
    ),

    # Flag potential doxxing content
    AnonymizationRule(
        name="flag_address_patterns",
        description="Flag text that looks like physical addresses",
        pattern=re.compile(
            r"\d+\s+\w+\s+(?:street|st|avenue|ave|road|rd|drive|dr|lane|ln|way|court|ct)\b",
            re.IGNORECASE,
        ),
        action=RuleAction.FLAG,
        priority=80,
    ),

    # Mask emails partially
    AnonymizationRule(
        name="mask_emails",
        description="Partially mask email addresses",
        pii_types={PIIType.EMAIL},
        action=RuleAction.REDACT,
        strategy=RedactionStrategy.MASK,
        priority=50,
    ),

    # Skip documentation URLs
    AnonymizationRule(
        name="skip_doc_urls",
        description="Skip URLs to documentation sites",
        pattern=re.compile(
            r"https?://(?:docs\.|documentation\.|wiki\.|help\.)",
            re.IGNORECASE,
        ),
        pii_types={PIIType.URL},
        action=RuleAction.SKIP,
        priority=70,
    ),

    # Skip common platform URLs
    AnonymizationRule(
        name="skip_platform_urls",
        description="Skip URLs to major platforms",
        pattern=re.compile(
            r"https?://(?:www\.)?"
            r"(?:github\.com|stackoverflow\.com|moltbook\.com|wikipedia\.org)",
            re.IGNORECASE,
        ),
        pii_types={PIIType.URL},
        action=RuleAction.SKIP,
        priority=60,
    ),
])


RESEARCH_RULES = RuleSet([
    # Hash all identifiers for research consistency
    AnonymizationRule(
        name="hash_all_identifiers",
        description="Hash all user identifiers consistently",
        pii_types={PIIType.MENTION, PIIType.USERNAME, PIIType.EMAIL},
        action=RuleAction.REDACT,
        strategy=RedactionStrategy.HASH,
        priority=50,
    ),

    # Generalize locations
    AnonymizationRule(
        name="generalize_locations",
        description="Generalize location information",
        pii_types={PIIType.LOCATION},
        action=RuleAction.REDACT,
        strategy=RedactionStrategy.GENERALIZE,
        priority=50,
    ),

    # Remove all URLs
    AnonymizationRule(
        name="remove_urls",
        description="Remove all URLs for privacy",
        pii_types={PIIType.URL},
        action=RuleAction.REDACT,
        strategy=RedactionStrategy.REPLACE,
        priority=40,
    ),
])


STRICT_RULES = RuleSet([
    # Replace all PII with placeholders
    AnonymizationRule(
        name="strict_replace",
        description="Replace all PII with type placeholders",
        action=RuleAction.REDACT,
        strategy=RedactionStrategy.REPLACE,
        priority=100,
    ),
])


class RuleEngine:
    """
    Engine for applying anonymization rules.

    Integrates with PIIDetector and Redactor.
    """

    def __init__(
        self,
        rule_set: Optional[RuleSet] = None,
    ) -> None:
        """
        Initialize rule engine.

        Args:
            rule_set: Rule set to use
        """
        self.rule_set = rule_set or MOLTBOOK_RULES

    def apply_rules(
        self,
        text: str,
        entities: list[Any],
    ) -> tuple[list[Any], list[Any], list[Any]]:
        """
        Apply rules to detected entities.

        Args:
            text: Original text
            entities: Detected PII entities

        Returns:
            Tuple of (to_redact, to_skip, to_flag)
        """
        to_redact = []
        to_skip = []
        to_flag = []

        for entity in entities:
            action, strategy, rule = self.rule_set.get_action(
                entity.text,
                entity.entity_type,
            )

            if action == RuleAction.SKIP:
                to_skip.append(entity)
            elif action == RuleAction.FLAG:
                to_flag.append(entity)
            else:  # REDACT or TRANSFORM
                # Attach strategy to entity for redactor
                entity.suggested_strategy = strategy
                to_redact.append(entity)

        return to_redact, to_skip, to_flag

    def get_redaction_strategy(
        self,
        entity: Any,
    ) -> Optional[RedactionStrategy]:
        """Get the recommended redaction strategy for an entity."""
        _, strategy, _ = self.rule_set.get_action(
            entity.text,
            entity.entity_type,
        )
        return strategy


def create_custom_rule(
    name: str,
    description: str,
    pattern: Optional[str] = None,
    pii_types: Optional[list[str]] = None,
    action: str = "redact",
    strategy: Optional[str] = None,
    priority: int = 50,
) -> AnonymizationRule:
    """
    Factory function to create custom rules.

    Args:
        name: Rule name
        description: Rule description
        pattern: Regex pattern (optional)
        pii_types: List of PII type names
        action: Action name
        strategy: Strategy name
        priority: Rule priority

    Returns:
        AnonymizationRule instance
    """
    compiled_pattern = re.compile(pattern) if pattern else None

    type_set = set()
    if pii_types:
        for t in pii_types:
            try:
                type_set.add(PIIType(t))
            except ValueError:
                logger.warning(f"Unknown PII type: {t}")

    rule_action = RuleAction(action.lower())
    rule_strategy = RedactionStrategy(strategy.lower()) if strategy else None

    return AnonymizationRule(
        name=name,
        description=description,
        pattern=compiled_pattern,
        pii_types=type_set,
        action=rule_action,
        strategy=rule_strategy,
        priority=priority,
    )


def load_rules_from_config(config: dict[str, Any]) -> RuleSet:
    """
    Load rules from configuration dictionary.

    Args:
        config: Configuration with "rules" list

    Returns:
        RuleSet instance
    """
    rules = []

    for rule_config in config.get("rules", []):
        rule = create_custom_rule(
            name=rule_config["name"],
            description=rule_config.get("description", ""),
            pattern=rule_config.get("pattern"),
            pii_types=rule_config.get("pii_types"),
            action=rule_config.get("action", "redact"),
            strategy=rule_config.get("strategy"),
            priority=rule_config.get("priority", 50),
        )
        rules.append(rule)

    return RuleSet(rules)
