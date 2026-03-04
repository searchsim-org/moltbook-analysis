"""
Hashing utilities for content fingerprinting and URL normalization.

Provides consistent hashing functions for deduplication and anonymization.
"""

import hashlib
import re
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse


def hash_content(content: str | bytes, algorithm: str = "sha256") -> str:
    """
    Hash content using the specified algorithm.

    Args:
        content: Content to hash (string or bytes)
        algorithm: Hash algorithm (sha256, sha1, md5)

    Returns:
        Hex-encoded hash string prefixed with algorithm
    """
    if isinstance(content, str):
        content = content.encode("utf-8")

    hasher = hashlib.new(algorithm)
    hasher.update(content)
    return f"{algorithm}:{hasher.hexdigest()}"


def hash_for_dedup(content: str | bytes) -> str:
    """
    Fast hash for deduplication (using xxhash if available).

    Args:
        content: Content to hash

    Returns:
        Hex-encoded hash string
    """
    if isinstance(content, str):
        content = content.encode("utf-8")

    try:
        import xxhash

        return xxhash.xxh64(content).hexdigest()
    except ImportError:
        # Fallback to hashlib
        return hashlib.md5(content).hexdigest()


def normalize_url(url: str) -> str:
    """
    Normalize URL for consistent deduplication.

    Normalizations applied:
    - Lowercase scheme and host
    - Remove default ports (80, 443)
    - Remove trailing slashes (except for root)
    - Sort query parameters
    - Remove fragments
    - Remove common tracking parameters

    Args:
        url: URL to normalize

    Returns:
        Normalized URL string
    """
    parsed = urlparse(url)

    # Lowercase scheme and host
    scheme = parsed.scheme.lower()
    host = parsed.netloc.lower()

    # Remove default ports
    if host.endswith(":80") and scheme == "http":
        host = host[:-3]
    elif host.endswith(":443") and scheme == "https":
        host = host[:-4]

    # Normalize path
    path = parsed.path
    if not path:
        path = "/"
    elif path != "/" and path.endswith("/"):
        path = path.rstrip("/")

    # Sort and filter query parameters
    query = parsed.query
    if query:
        params = parse_qs(query, keep_blank_values=True)
        # Remove common tracking parameters
        tracking_params = {
            "utm_source",
            "utm_medium",
            "utm_campaign",
            "utm_term",
            "utm_content",
            "fbclid",
            "gclid",
            "ref",
            "source",
        }
        params = {k: v for k, v in params.items() if k.lower() not in tracking_params}
        # Sort parameters
        query = urlencode(sorted(params.items()), doseq=True)

    # Reconstruct URL without fragment
    normalized = urlunparse((scheme, host, path, "", query, ""))

    return normalized


def extract_domain(url: str) -> str:
    """
    Extract domain from URL.

    Args:
        url: URL to extract domain from

    Returns:
        Domain string (e.g., "moltbook.com")
    """
    parsed = urlparse(url)
    host = parsed.netloc.lower()

    # Remove port if present
    if ":" in host:
        host = host.split(":")[0]

    return host


def generate_ulid() -> str:
    """
    Generate a ULID (Universally Unique Lexicographically Sortable Identifier).

    Returns:
        ULID string
    """
    import ulid

    return str(ulid.new())


def hmac_hash(value: str, salt: str) -> str:
    """
    Generate HMAC-SHA256 hash for consistent anonymization.

    Args:
        value: Value to hash
        salt: Salt for the HMAC

    Returns:
        Hex-encoded HMAC hash
    """
    import hmac

    return hmac.new(
        salt.encode("utf-8"), value.encode("utf-8"), hashlib.sha256
    ).hexdigest()


# Regex patterns for content extraction
URL_PATTERN = re.compile(
    r"https?://(?:[-\w.]|(?:%[\da-fA-F]{2}))+[^\s]*", re.IGNORECASE
)
EMAIL_PATTERN = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")
MENTION_PATTERN = re.compile(r"@[\w_]+")


def extract_urls(text: str) -> list[str]:
    """Extract all URLs from text."""
    return URL_PATTERN.findall(text)


def extract_emails(text: str) -> list[str]:
    """Extract all email addresses from text."""
    return EMAIL_PATTERN.findall(text)


def extract_mentions(text: str) -> list[str]:
    """Extract all @mentions from text."""
    return MENTION_PATTERN.findall(text)
