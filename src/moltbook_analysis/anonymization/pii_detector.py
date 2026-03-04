"""
PII detection using Microsoft Presidio and custom recognizers.

Detects personally identifiable information in text content.
"""

import re
from dataclasses import dataclass
from enum import Enum
from typing import Any, Optional

from moltbook_analysis.utils.logging import get_logger

logger = get_logger(__name__)


class PIIType(str, Enum):
    """Types of PII that can be detected."""

    EMAIL = "EMAIL"
    PHONE = "PHONE"
    IP_ADDRESS = "IP_ADDRESS"
    URL = "URL"
    CREDIT_CARD = "CREDIT_CARD"
    SSN = "SSN"
    API_KEY = "API_KEY"
    USERNAME = "USERNAME"
    MENTION = "MENTION"
    NAME = "NAME"
    LOCATION = "LOCATION"
    DATE_OF_BIRTH = "DATE_OF_BIRTH"
    MEDICAL = "MEDICAL"
    CUSTOM = "CUSTOM"


@dataclass
class PIIEntity:
    """Detected PII entity."""

    entity_type: PIIType
    text: str
    start: int
    end: int
    score: float
    recognizer: str


class PIIDetector:
    """
    Multi-strategy PII detector.

    Uses Microsoft Presidio when available, with fallback to regex patterns.
    Includes custom recognizers for platform-specific patterns.
    """

    # Regex patterns for fallback detection
    PATTERNS = {
        PIIType.EMAIL: re.compile(
            r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b",
            re.IGNORECASE,
        ),
        PIIType.PHONE: re.compile(
            r"""
            (?:
                (?:\+?1[-.\s]?)?  # Country code
                (?:\([0-9]{3}\)|[0-9]{3})  # Area code
                [-.\s]?
                [0-9]{3}
                [-.\s]?
                [0-9]{4}
            )
            """,
            re.VERBOSE,
        ),
        PIIType.IP_ADDRESS: re.compile(
            r"\b(?:(?:25[0-5]|2[0-4][0-9]|[01]?[0-9][0-9]?)\.){3}"
            r"(?:25[0-5]|2[0-4][0-9]|[01]?[0-9][0-9]?)\b"
        ),
        PIIType.URL: re.compile(
            r"https?://[^\s<>\"{}|\\^`\[\]]+",
            re.IGNORECASE,
        ),
        PIIType.CREDIT_CARD: re.compile(
            r"\b(?:4[0-9]{12}(?:[0-9]{3})?|"  # Visa
            r"5[1-5][0-9]{14}|"  # MasterCard
            r"3[47][0-9]{13}|"  # American Express
            r"6(?:011|5[0-9]{2})[0-9]{12})\b"  # Discover
        ),
        PIIType.SSN: re.compile(
            r"\b(?!000|666|9\d{2})\d{3}[-\s]?(?!00)\d{2}[-\s]?(?!0000)\d{4}\b"
        ),
        PIIType.API_KEY: re.compile(
            r"""
            (?:
                # Generic API key patterns
                (?:api[_-]?key|apikey|access[_-]?token|secret[_-]?key)
                \s*[:=]\s*
                ['"]?([a-zA-Z0-9_-]{20,})['"]?
            )|(?:
                # AWS-style keys
                (?:AKIA|ABIA|ACCA|ASIA)[A-Z0-9]{16}
            )|(?:
                # GitHub tokens
                gh[pousr]_[A-Za-z0-9_]{36,}
            )|(?:
                # Generic long alphanumeric strings that look like keys
                \b[a-f0-9]{32,64}\b
            )
            """,
            re.VERBOSE | re.IGNORECASE,
        ),
        PIIType.MENTION: re.compile(
            r"(?:^|(?<=\s))@[A-Za-z0-9_]{1,50}\b"
        ),
        PIIType.USERNAME: re.compile(
            r"(?:^|(?<=\s))u/[A-Za-z0-9_-]{3,50}\b"
        ),
    }

    def __init__(
        self,
        use_presidio: bool = True,
        custom_patterns: Optional[dict[str, re.Pattern]] = None,
        score_threshold: float = 0.5,
        enabled_types: Optional[set[PIIType]] = None,
    ) -> None:
        """
        Initialize the PII detector.

        Args:
            use_presidio: Whether to use Presidio if available
            custom_patterns: Additional regex patterns for detection
            score_threshold: Minimum confidence score for detection
            enabled_types: PII types to detect (None = all)
        """
        self.score_threshold = score_threshold
        self.enabled_types = enabled_types or set(PIIType)
        self.custom_patterns = custom_patterns or {}

        # Try to initialize Presidio
        self._presidio_analyzer = None
        if use_presidio:
            self._init_presidio()

        logger.info(
            "PIIDetector initialized",
            use_presidio=self._presidio_analyzer is not None,
            enabled_types=len(self.enabled_types),
        )

    def _init_presidio(self) -> None:
        """Initialize Presidio analyzer if available."""
        try:
            from presidio_analyzer import AnalyzerEngine
            from presidio_analyzer.nlp_engine import NlpEngineProvider

            # Create NLP engine with spaCy
            provider = NlpEngineProvider(nlp_configuration={
                "nlp_engine_name": "spacy",
                "models": [{"lang_code": "en", "model_name": "en_core_web_sm"}],
            })
            nlp_engine = provider.create_engine()

            self._presidio_analyzer = AnalyzerEngine(nlp_engine=nlp_engine)

            # Add custom recognizers
            self._add_custom_presidio_recognizers()

            logger.info("Presidio analyzer initialized")
        except ImportError as e:
            logger.warning("Presidio not available, using regex fallback", error=str(e))
        except Exception as e:
            logger.warning("Failed to initialize Presidio", error=str(e))

    def _add_custom_presidio_recognizers(self) -> None:
        """Add custom recognizers to Presidio."""
        if self._presidio_analyzer is None:
            return

        try:
            from presidio_analyzer import Pattern, PatternRecognizer

            # API key recognizer
            api_key_recognizer = PatternRecognizer(
                supported_entity="API_KEY",
                patterns=[
                    Pattern(
                        name="api_key_assignment",
                        regex=r"(?:api[_-]?key|apikey|access[_-]?token|secret[_-]?key)\s*[:=]\s*['\"]?([a-zA-Z0-9_-]{20,})['\"]?",
                        score=0.8,
                    ),
                    Pattern(
                        name="aws_key",
                        regex=r"(?:AKIA|ABIA|ACCA|ASIA)[A-Z0-9]{16}",
                        score=0.9,
                    ),
                    Pattern(
                        name="github_token",
                        regex=r"gh[pousr]_[A-Za-z0-9_]{36,}",
                        score=0.9,
                    ),
                ],
            )
            self._presidio_analyzer.registry.add_recognizer(api_key_recognizer)

            # Moltbook mention recognizer
            mention_recognizer = PatternRecognizer(
                supported_entity="MENTION",
                patterns=[
                    Pattern(
                        name="at_mention",
                        regex=r"(?:^|(?<=\s))@[A-Za-z0-9_]{1,50}\b",
                        score=0.7,
                    ),
                    Pattern(
                        name="u_mention",
                        regex=r"(?:^|(?<=\s))u/[A-Za-z0-9_-]{3,50}\b",
                        score=0.7,
                    ),
                ],
            )
            self._presidio_analyzer.registry.add_recognizer(mention_recognizer)

        except Exception as e:
            logger.warning("Failed to add custom Presidio recognizers", error=str(e))

    def detect(self, text: str) -> list[PIIEntity]:
        """
        Detect PII in text.

        Args:
            text: Text to analyze

        Returns:
            List of detected PII entities
        """
        if not text:
            return []

        entities = []

        # Use Presidio if available
        if self._presidio_analyzer:
            entities.extend(self._detect_with_presidio(text))
        else:
            entities.extend(self._detect_with_regex(text))

        # Add custom pattern matches
        entities.extend(self._detect_custom_patterns(text))

        # Filter by score and enabled types
        entities = [
            e for e in entities
            if e.score >= self.score_threshold and e.entity_type in self.enabled_types
        ]

        # Deduplicate overlapping entities (keep highest score)
        entities = self._deduplicate_entities(entities)

        return entities

    def _detect_with_presidio(self, text: str) -> list[PIIEntity]:
        """Detect PII using Presidio."""
        entities = []

        try:
            results = self._presidio_analyzer.analyze(
                text=text,
                language="en",
                entities=None,  # Detect all
            )

            for result in results:
                pii_type = self._map_presidio_type(result.entity_type)
                if pii_type:
                    entities.append(PIIEntity(
                        entity_type=pii_type,
                        text=text[result.start:result.end],
                        start=result.start,
                        end=result.end,
                        score=result.score,
                        recognizer="presidio",
                    ))

        except Exception as e:
            logger.warning("Presidio detection failed", error=str(e))
            # Fallback to regex
            entities.extend(self._detect_with_regex(text))

        return entities

    def _detect_with_regex(self, text: str) -> list[PIIEntity]:
        """Detect PII using regex patterns."""
        entities = []

        for pii_type, pattern in self.PATTERNS.items():
            if pii_type not in self.enabled_types:
                continue

            for match in pattern.finditer(text):
                entities.append(PIIEntity(
                    entity_type=pii_type,
                    text=match.group(),
                    start=match.start(),
                    end=match.end(),
                    score=0.8,  # Default confidence for regex
                    recognizer="regex",
                ))

        return entities

    def _detect_custom_patterns(self, text: str) -> list[PIIEntity]:
        """Detect PII using custom patterns."""
        entities = []

        for name, pattern in self.custom_patterns.items():
            for match in pattern.finditer(text):
                entities.append(PIIEntity(
                    entity_type=PIIType.CUSTOM,
                    text=match.group(),
                    start=match.start(),
                    end=match.end(),
                    score=0.7,
                    recognizer=f"custom:{name}",
                ))

        return entities

    def _map_presidio_type(self, presidio_type: str) -> Optional[PIIType]:
        """Map Presidio entity type to PIIType."""
        mapping = {
            "EMAIL_ADDRESS": PIIType.EMAIL,
            "PHONE_NUMBER": PIIType.PHONE,
            "IP_ADDRESS": PIIType.IP_ADDRESS,
            "URL": PIIType.URL,
            "CREDIT_CARD": PIIType.CREDIT_CARD,
            "US_SSN": PIIType.SSN,
            "API_KEY": PIIType.API_KEY,
            "MENTION": PIIType.MENTION,
            "PERSON": PIIType.NAME,
            "LOCATION": PIIType.LOCATION,
            "DATE_TIME": PIIType.DATE_OF_BIRTH,
            "MEDICAL_LICENSE": PIIType.MEDICAL,
            "NRP": PIIType.NAME,  # Nationality, religious, political group
        }
        return mapping.get(presidio_type)

    def _deduplicate_entities(self, entities: list[PIIEntity]) -> list[PIIEntity]:
        """Remove overlapping entities, keeping highest score."""
        if not entities:
            return []

        # Sort by start position, then by score (descending)
        sorted_entities = sorted(
            entities,
            key=lambda e: (e.start, -e.score),
        )

        result = []
        last_end = -1

        for entity in sorted_entities:
            if entity.start >= last_end:
                result.append(entity)
                last_end = entity.end
            elif entity.score > result[-1].score:
                # Higher score entity overlaps - replace
                result[-1] = entity
                last_end = entity.end

        return result

    def get_statistics(self) -> dict[str, Any]:
        """Get detector statistics."""
        return {
            "use_presidio": self._presidio_analyzer is not None,
            "enabled_types": [t.value for t in self.enabled_types],
            "custom_patterns": list(self.custom_patterns.keys()),
            "score_threshold": self.score_threshold,
        }


class BatchPIIDetector:
    """
    Batch PII detection for processing multiple texts efficiently.
    """

    def __init__(
        self,
        detector: Optional[PIIDetector] = None,
        batch_size: int = 100,
    ) -> None:
        """
        Initialize batch detector.

        Args:
            detector: PIIDetector instance
            batch_size: Size of batches for processing
        """
        self.detector = detector or PIIDetector()
        self.batch_size = batch_size

    def detect_batch(
        self,
        texts: list[str],
    ) -> list[list[PIIEntity]]:
        """
        Detect PII in a batch of texts.

        Args:
            texts: List of texts to analyze

        Returns:
            List of entity lists for each text
        """
        results = []

        for text in texts:
            entities = self.detector.detect(text)
            results.append(entities)

        return results

    def has_pii(self, text: str) -> bool:
        """Quick check if text contains any PII."""
        entities = self.detector.detect(text)
        return len(entities) > 0

    def filter_pii_types(
        self,
        text: str,
        pii_types: set[PIIType],
    ) -> list[PIIEntity]:
        """Detect only specific PII types."""
        all_entities = self.detector.detect(text)
        return [e for e in all_entities if e.entity_type in pii_types]
