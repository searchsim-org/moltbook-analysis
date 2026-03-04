"""
Content redaction for PII anonymization.

Provides multiple redaction strategies while preserving content structure.
"""

import hashlib
import hmac
import re
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Optional

from moltbook_analysis.anonymization.pii_detector import PIIEntity, PIIType
from moltbook_analysis.utils.logging import get_logger

logger = get_logger(__name__)


class RedactionStrategy(str, Enum):
    """Strategies for redacting PII."""

    REPLACE = "replace"  # Replace with placeholder
    HASH = "hash"  # Replace with consistent hash
    MASK = "mask"  # Partially mask (show first/last chars)
    REMOVE = "remove"  # Remove entirely
    GENERALIZE = "generalize"  # Replace with category


@dataclass
class RedactionResult:
    """Result of redacting a single entity."""

    original: str
    redacted: str
    entity_type: PIIType
    strategy: RedactionStrategy
    start: int
    end: int


@dataclass
class RedactedContent:
    """Result of redacting entire content."""

    original_text: str
    redacted_text: str
    redactions: list[RedactionResult]
    pii_count: int


class Redactor:
    """
    PII redactor with multiple strategies.

    Supports:
    - Placeholder replacement (e.g., [EMAIL])
    - Consistent hashing (HMAC-SHA256)
    - Partial masking (e.g., j***@example.com)
    - Complete removal
    - Generalization (e.g., "California" -> "[LOCATION]")
    """

    # Default placeholders by PII type
    PLACEHOLDERS = {
        PIIType.EMAIL: "[EMAIL]",
        PIIType.PHONE: "[PHONE]",
        PIIType.IP_ADDRESS: "[IP_ADDRESS]",
        PIIType.URL: "[URL]",
        PIIType.CREDIT_CARD: "[CREDIT_CARD]",
        PIIType.SSN: "[SSN]",
        PIIType.API_KEY: "[API_KEY]",
        PIIType.USERNAME: "[USER]",
        PIIType.MENTION: "[MENTION]",
        PIIType.NAME: "[NAME]",
        PIIType.LOCATION: "[LOCATION]",
        PIIType.DATE_OF_BIRTH: "[DATE]",
        PIIType.MEDICAL: "[MEDICAL]",
        PIIType.CUSTOM: "[REDACTED]",
    }

    def __init__(
        self,
        default_strategy: RedactionStrategy = RedactionStrategy.HASH,
        hash_secret: Optional[str] = None,
        hash_prefix_length: int = 8,
        type_strategies: Optional[dict[PIIType, RedactionStrategy]] = None,
        custom_placeholders: Optional[dict[PIIType, str]] = None,
    ) -> None:
        """
        Initialize the redactor.

        Args:
            default_strategy: Default redaction strategy
            hash_secret: Secret key for HMAC hashing (generates random if None)
            hash_prefix_length: Length of hash prefix to use
            type_strategies: Per-type strategy overrides
            custom_placeholders: Custom placeholder strings
        """
        self.default_strategy = default_strategy
        self.hash_prefix_length = hash_prefix_length
        self.type_strategies = type_strategies or {}
        self.placeholders = {**self.PLACEHOLDERS, **(custom_placeholders or {})}

        # Generate or use provided hash secret
        if hash_secret:
            self._hash_secret = hash_secret.encode("utf-8")
        else:
            import secrets
            self._hash_secret = secrets.token_bytes(32)

        # Hash cache for consistency
        self._hash_cache: dict[str, str] = {}

        logger.info(
            "Redactor initialized",
            default_strategy=default_strategy.value,
            hash_prefix_length=hash_prefix_length,
        )

    def redact(
        self,
        text: str,
        entities: list[PIIEntity],
        preserve_format: bool = True,
    ) -> RedactedContent:
        """
        Redact PII from text.

        Args:
            text: Original text
            entities: Detected PII entities
            preserve_format: Try to preserve text formatting

        Returns:
            RedactedContent with redacted text and details
        """
        if not entities:
            return RedactedContent(
                original_text=text,
                redacted_text=text,
                redactions=[],
                pii_count=0,
            )

        # Sort entities by position (reverse order for safe replacement)
        sorted_entities = sorted(entities, key=lambda e: e.start, reverse=True)

        redacted_text = text
        redactions = []

        for entity in sorted_entities:
            strategy = self.type_strategies.get(entity.entity_type, self.default_strategy)
            replacement = self._get_replacement(entity, strategy, preserve_format)

            redactions.append(RedactionResult(
                original=entity.text,
                redacted=replacement,
                entity_type=entity.entity_type,
                strategy=strategy,
                start=entity.start,
                end=entity.end,
            ))

            redacted_text = (
                redacted_text[:entity.start]
                + replacement
                + redacted_text[entity.end:]
            )

        # Reverse redactions to match original order
        redactions.reverse()

        return RedactedContent(
            original_text=text,
            redacted_text=redacted_text,
            redactions=redactions,
            pii_count=len(redactions),
        )

    def _get_replacement(
        self,
        entity: PIIEntity,
        strategy: RedactionStrategy,
        preserve_format: bool,
    ) -> str:
        """Get replacement string for an entity."""
        if strategy == RedactionStrategy.REPLACE:
            return self.placeholders.get(entity.entity_type, "[REDACTED]")

        elif strategy == RedactionStrategy.HASH:
            return self._hash_value(entity.text, entity.entity_type)

        elif strategy == RedactionStrategy.MASK:
            return self._mask_value(entity.text, entity.entity_type, preserve_format)

        elif strategy == RedactionStrategy.REMOVE:
            return ""

        elif strategy == RedactionStrategy.GENERALIZE:
            return self._generalize_value(entity.text, entity.entity_type)

        return self.placeholders.get(entity.entity_type, "[REDACTED]")

    def _hash_value(self, value: str, pii_type: PIIType) -> str:
        """Generate consistent hash for a value."""
        # Check cache
        cache_key = f"{pii_type.value}:{value}"
        if cache_key in self._hash_cache:
            return self._hash_cache[cache_key]

        # Generate HMAC-SHA256 hash
        h = hmac.new(
            self._hash_secret,
            value.encode("utf-8"),
            hashlib.sha256,
        )
        hash_hex = h.hexdigest()[:self.hash_prefix_length]

        # Format with type prefix
        result = f"[{pii_type.value}:{hash_hex}]"

        # Cache for consistency
        self._hash_cache[cache_key] = result

        return result

    def _mask_value(
        self,
        value: str,
        pii_type: PIIType,
        preserve_format: bool,
    ) -> str:
        """Partially mask a value."""
        if not preserve_format:
            return self.placeholders.get(pii_type, "[REDACTED]")

        if pii_type == PIIType.EMAIL:
            return self._mask_email(value)
        elif pii_type == PIIType.PHONE:
            return self._mask_phone(value)
        elif pii_type == PIIType.IP_ADDRESS:
            return self._mask_ip(value)
        elif pii_type == PIIType.CREDIT_CARD:
            return self._mask_credit_card(value)
        elif pii_type in (PIIType.USERNAME, PIIType.MENTION):
            return self._mask_username(value)
        else:
            # Generic masking
            if len(value) <= 4:
                return "*" * len(value)
            return value[0] + "*" * (len(value) - 2) + value[-1]

    def _mask_email(self, email: str) -> str:
        """Mask email address."""
        if "@" not in email:
            return "*" * len(email)

        local, domain = email.rsplit("@", 1)
        if len(local) <= 2:
            masked_local = "*" * len(local)
        else:
            masked_local = local[0] + "*" * (len(local) - 2) + local[-1]

        return f"{masked_local}@{domain}"

    def _mask_phone(self, phone: str) -> str:
        """Mask phone number, keeping last 4 digits."""
        digits = re.sub(r"\D", "", phone)
        if len(digits) <= 4:
            return "*" * len(phone)

        # Keep formatting but mask digits
        result = phone
        digit_positions = [i for i, c in enumerate(phone) if c.isdigit()]
        mask_count = len(digit_positions) - 4

        for i, pos in enumerate(digit_positions):
            if i < mask_count:
                result = result[:pos] + "*" + result[pos + 1:]

        return result

    def _mask_ip(self, ip: str) -> str:
        """Mask IP address, keeping first octet."""
        parts = ip.split(".")
        if len(parts) == 4:
            return f"{parts[0]}.*.*.*"
        return "***.***.***.***"

    def _mask_credit_card(self, cc: str) -> str:
        """Mask credit card, keeping last 4 digits."""
        digits = re.sub(r"\D", "", cc)
        if len(digits) < 4:
            return "*" * len(cc)

        # Standard format: **** **** **** 1234
        last_four = digits[-4:]
        return f"**** **** **** {last_four}"

    def _mask_username(self, username: str) -> str:
        """Mask username."""
        # Keep prefix (@ or u/)
        prefix = ""
        name = username

        if username.startswith("@"):
            prefix = "@"
            name = username[1:]
        elif username.startswith("u/"):
            prefix = "u/"
            name = username[2:]

        if len(name) <= 2:
            return prefix + "*" * len(name)

        return prefix + name[0] + "*" * (len(name) - 1)

    def _generalize_value(self, value: str, pii_type: PIIType) -> str:
        """Generalize a value to a broader category."""
        # For most types, just use the placeholder
        if pii_type == PIIType.LOCATION:
            # Could implement geographic generalization
            return "[LOCATION]"
        elif pii_type == PIIType.DATE_OF_BIRTH:
            # Generalize to year range
            return "[DATE]"
        elif pii_type == PIIType.NAME:
            return "[PERSON]"

        return self.placeholders.get(pii_type, "[REDACTED]")

    def get_hash_mapping(self) -> dict[str, str]:
        """
        Get the mapping of original values to hashes.

        WARNING: Contains sensitive data - handle securely.
        """
        return self._hash_cache.copy()

    def clear_hash_cache(self) -> None:
        """Clear the hash cache."""
        self._hash_cache.clear()


class BatchRedactor:
    """
    Batch redaction for processing multiple texts.
    """

    def __init__(
        self,
        redactor: Optional[Redactor] = None,
    ) -> None:
        """
        Initialize batch redactor.

        Args:
            redactor: Redactor instance to use
        """
        self.redactor = redactor or Redactor()
        self._total_redactions = 0
        self._texts_processed = 0

    def redact_batch(
        self,
        texts_and_entities: list[tuple[str, list[PIIEntity]]],
    ) -> list[RedactedContent]:
        """
        Redact PII from a batch of texts.

        Args:
            texts_and_entities: List of (text, entities) tuples

        Returns:
            List of RedactedContent objects
        """
        results = []

        for text, entities in texts_and_entities:
            result = self.redactor.redact(text, entities)
            results.append(result)
            self._total_redactions += result.pii_count
            self._texts_processed += 1

        return results

    def get_statistics(self) -> dict[str, Any]:
        """Get batch redaction statistics."""
        return {
            "texts_processed": self._texts_processed,
            "total_redactions": self._total_redactions,
            "avg_redactions_per_text": (
                self._total_redactions / self._texts_processed
                if self._texts_processed > 0
                else 0
            ),
        }


class StructurePreservingRedactor:
    """
    Redactor that preserves document structure (JSON, XML, etc.).
    """

    def __init__(
        self,
        redactor: Optional[Redactor] = None,
    ) -> None:
        """
        Initialize structure-preserving redactor.

        Args:
            redactor: Base redactor to use
        """
        self.redactor = redactor or Redactor()

    def redact_json(
        self,
        data: dict[str, Any],
        entities_by_path: dict[str, list[PIIEntity]],
    ) -> dict[str, Any]:
        """
        Redact PII from JSON structure.

        Args:
            data: JSON data
            entities_by_path: Entities keyed by JSON path

        Returns:
            Redacted JSON data
        """
        import copy
        result = copy.deepcopy(data)

        for path, entities in entities_by_path.items():
            value = self._get_by_path(result, path)
            if isinstance(value, str):
                redacted = self.redactor.redact(value, entities)
                self._set_by_path(result, path, redacted.redacted_text)

        return result

    def _get_by_path(self, data: Any, path: str) -> Any:
        """Get value from nested structure by path."""
        keys = path.split(".")
        current = data

        for key in keys:
            if isinstance(current, dict):
                current = current.get(key)
            elif isinstance(current, list) and key.isdigit():
                current = current[int(key)]
            else:
                return None

        return current

    def _set_by_path(self, data: Any, path: str, value: Any) -> None:
        """Set value in nested structure by path."""
        keys = path.split(".")
        current = data

        for key in keys[:-1]:
            if isinstance(current, dict):
                current = current.get(key, {})
            elif isinstance(current, list) and key.isdigit():
                current = current[int(key)]

        final_key = keys[-1]
        if isinstance(current, dict):
            current[final_key] = value
        elif isinstance(current, list) and final_key.isdigit():
            current[int(final_key)] = value
