"""
Anonymization pipeline for PII removal.

Integrates PII detection, redaction, and consistent hashing.
"""

import re
from dataclasses import dataclass
from typing import Optional

from moltbook_analysis.anonymization.hasher import ConsistentHasher
from moltbook_analysis.utils.logging import get_logger

logger = get_logger(__name__)


@dataclass
class AnonymizationResult:
    """Result of anonymizing content."""

    original_length: int
    anonymized_text: str
    entities_found: list[dict]
    entities_redacted: int


class AnonymizationPipeline:
    """
    Pipeline for detecting and removing PII from content.

    Features:
    - Multiple PII type detection
    - Consistent hashing for identity preservation
    - Structure-preserving redaction
    - Custom entity recognizers
    """

    # Regex patterns for PII detection
    EMAIL_PATTERN = re.compile(
        r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}",
        re.IGNORECASE,
    )
    MENTION_PATTERN = re.compile(r"@[\w_]+")
    API_KEY_PATTERNS = [
        re.compile(r"sk-[a-zA-Z0-9]{20,}"),  # OpenAI
        re.compile(r"sk-ant-[a-zA-Z0-9-]{20,}"),  # Anthropic
        re.compile(r"[a-f0-9]{32,}"),  # Generic hex keys
    ]
    URL_PATTERN = re.compile(
        r"https?://(?:[-\w.]|(?:%[\da-fA-F]{2}))+[^\s]*",
        re.IGNORECASE,
    )
    PHONE_PATTERN = re.compile(
        r"(?:\+\d{1,3}[-.\s]?)?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}"
    )
    IP_PATTERN = re.compile(
        r"\b(?:\d{1,3}\.){3}\d{1,3}\b"
    )

    def __init__(
        self,
        hash_salt: str = "default-salt-change-me",
        placeholder_format: str = "<{entity_type}>",
        redact_emails: bool = True,
        redact_mentions: bool = True,
        redact_api_keys: bool = True,
        redact_urls: bool = False,
        redact_phones: bool = True,
        redact_ips: bool = True,
    ) -> None:
        """
        Initialize the anonymization pipeline.

        Args:
            hash_salt: Salt for consistent hashing
            placeholder_format: Format for redaction placeholders
            redact_emails: Redact email addresses
            redact_mentions: Redact @mentions
            redact_api_keys: Redact API keys
            redact_urls: Redact URLs (disabled by default)
            redact_phones: Redact phone numbers
            redact_ips: Redact IP addresses
        """
        self.hasher = ConsistentHasher(salt=hash_salt)
        self.placeholder_format = placeholder_format
        self.redact_emails = redact_emails
        self.redact_mentions = redact_mentions
        self.redact_api_keys = redact_api_keys
        self.redact_urls = redact_urls
        self.redact_phones = redact_phones
        self.redact_ips = redact_ips

        logger.info("Anonymization pipeline initialized")

    async def anonymize_content(self, text: str) -> AnonymizationResult:
        """
        Anonymize text content by detecting and redacting PII.

        Args:
            text: Text to anonymize

        Returns:
            AnonymizationResult with anonymized text and detected entities
        """
        original_length = len(text)
        entities = []
        anonymized = text

        # Detect and redact each PII type
        if self.redact_emails:
            anonymized, email_entities = self._redact_emails(anonymized)
            entities.extend(email_entities)

        if self.redact_mentions:
            anonymized, mention_entities = self._redact_mentions(anonymized)
            entities.extend(mention_entities)

        if self.redact_api_keys:
            anonymized, api_entities = self._redact_api_keys(anonymized)
            entities.extend(api_entities)

        if self.redact_phones:
            anonymized, phone_entities = self._redact_phones(anonymized)
            entities.extend(phone_entities)

        if self.redact_ips:
            anonymized, ip_entities = self._redact_ips(anonymized)
            entities.extend(ip_entities)

        if self.redact_urls:
            anonymized, url_entities = self._redact_urls(anonymized)
            entities.extend(url_entities)

        return AnonymizationResult(
            original_length=original_length,
            anonymized_text=anonymized,
            entities_found=entities,
            entities_redacted=len(entities),
        )

    def _redact_emails(self, text: str) -> tuple[str, list[dict]]:
        """Redact email addresses."""
        entities = []

        def replace(match):
            original = match.group(0)
            hashed = self.hasher.hash(original)[:8]
            entities.append({
                "type": "EMAIL",
                "original_hash": hashed,
                "position": match.start(),
            })
            return self.placeholder_format.format(entity_type=f"EMAIL_{hashed}")

        text = self.EMAIL_PATTERN.sub(replace, text)
        return text, entities

    def _redact_mentions(self, text: str) -> tuple[str, list[dict]]:
        """Redact @mentions."""
        entities = []

        def replace(match):
            original = match.group(0)
            hashed = self.hasher.hash(original)[:8]
            entities.append({
                "type": "MENTION",
                "original_hash": hashed,
                "position": match.start(),
            })
            return self.placeholder_format.format(entity_type=f"USER_{hashed}")

        text = self.MENTION_PATTERN.sub(replace, text)
        return text, entities

    def _redact_api_keys(self, text: str) -> tuple[str, list[dict]]:
        """Redact API keys."""
        entities = []

        for pattern in self.API_KEY_PATTERNS:
            def replace(match):
                entities.append({
                    "type": "API_KEY",
                    "position": match.start(),
                })
                return self.placeholder_format.format(entity_type="API_KEY")

            text = pattern.sub(replace, text)

        return text, entities

    def _redact_phones(self, text: str) -> tuple[str, list[dict]]:
        """Redact phone numbers."""
        entities = []

        def replace(match):
            entities.append({
                "type": "PHONE",
                "position": match.start(),
            })
            return self.placeholder_format.format(entity_type="PHONE")

        text = self.PHONE_PATTERN.sub(replace, text)
        return text, entities

    def _redact_ips(self, text: str) -> tuple[str, list[dict]]:
        """Redact IP addresses."""
        entities = []

        def replace(match):
            ip = match.group(0)
            # Don't redact common local IPs
            if ip.startswith(("127.", "0.", "192.168.", "10.")):
                return ip
            entities.append({
                "type": "IP_ADDRESS",
                "position": match.start(),
            })
            return self.placeholder_format.format(entity_type="IP")

        text = self.IP_PATTERN.sub(replace, text)
        return text, entities

    def _redact_urls(self, text: str) -> tuple[str, list[dict]]:
        """Redact URLs."""
        entities = []

        def replace(match):
            url = match.group(0)
            # Keep moltbook URLs
            if "moltbook.com" in url.lower():
                return url
            entities.append({
                "type": "URL",
                "position": match.start(),
            })
            return self.placeholder_format.format(entity_type="URL")

        text = self.URL_PATTERN.sub(replace, text)
        return text, entities

    def hash_identifier(self, identifier: str) -> str:
        """
        Hash an identifier consistently.

        Args:
            identifier: Identifier to hash (username, email, etc.)

        Returns:
            Hashed identifier
        """
        return f"hash:{self.hasher.hash(identifier)}"

    async def anonymize_actor(self, actor: dict) -> dict:
        """
        Anonymize actor data.

        Args:
            actor: Actor dictionary

        Returns:
            Anonymized actor
        """
        anonymized = actor.copy()

        # Hash handle if present
        if "handle" in anonymized and anonymized["handle"]:
            anonymized["handle"] = self.hash_identifier(anonymized["handle"])
            anonymized["handle_hashed"] = True

        # Hash source_id
        if "source_id" in anonymized:
            anonymized["source_id_hash"] = self.hasher.hash(anonymized["source_id"])[:16]

        # Remove display name
        if "display_name" in anonymized:
            anonymized["display_name"] = None

        return anonymized
