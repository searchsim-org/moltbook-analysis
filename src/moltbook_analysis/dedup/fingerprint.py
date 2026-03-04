"""
Content fingerprinting utilities.

Provides various fingerprinting methods for content deduplication.
"""

import hashlib
import re
from typing import Optional


def compute_content_hash(
    text: str,
    algorithm: str = "sha256",
    normalize: bool = True,
) -> str:
    """
    Compute a cryptographic hash of text content.

    Args:
        text: Text to hash
        algorithm: Hash algorithm (sha256, sha1, md5)
        normalize: Whether to normalize text first

    Returns:
        Hex-encoded hash with algorithm prefix
    """
    if normalize:
        text = normalize_text(text)

    content = text.encode("utf-8")
    hasher = hashlib.new(algorithm)
    hasher.update(content)

    return f"{algorithm}:{hasher.hexdigest()}"


def normalize_text(text: str) -> str:
    """
    Normalize text for consistent hashing.

    - Lowercase
    - Normalize whitespace
    - Remove leading/trailing whitespace
    """
    text = text.lower()
    text = " ".join(text.split())
    return text.strip()


def compute_shingle_fingerprint(
    text: str,
    shingle_size: int = 5,
    num_hashes: int = 100,
) -> set[int]:
    """
    Compute MinHash-style shingle fingerprint.

    Useful for Jaccard similarity estimation.

    Args:
        text: Text to fingerprint
        shingle_size: Character n-gram size
        num_hashes: Number of hash functions

    Returns:
        Set of minimum hash values
    """
    # Generate character shingles
    shingles = set()
    text = normalize_text(text)

    for i in range(len(text) - shingle_size + 1):
        shingle = text[i : i + shingle_size]
        shingles.add(shingle)

    if not shingles:
        return set()

    # Compute minimum hashes
    min_hashes = set()
    for seed in range(num_hashes):
        min_hash = float("inf")
        for shingle in shingles:
            h = hash((shingle, seed)) & 0xFFFFFFFF
            min_hash = min(min_hash, h)
        min_hashes.add(int(min_hash))

    return min_hashes


def estimate_jaccard_similarity(fp1: set[int], fp2: set[int]) -> float:
    """
    Estimate Jaccard similarity from MinHash fingerprints.

    Args:
        fp1: First fingerprint set
        fp2: Second fingerprint set

    Returns:
        Estimated Jaccard similarity (0.0 to 1.0)
    """
    if not fp1 or not fp2:
        return 0.0

    intersection = len(fp1 & fp2)
    union = len(fp1 | fp2)

    return intersection / union if union > 0 else 0.0


def extract_text_features(text: str) -> dict:
    """
    Extract features useful for duplicate detection.

    Args:
        text: Text to analyze

    Returns:
        Dictionary of features
    """
    # Normalize
    normalized = normalize_text(text)
    words = normalized.split()

    # Extract features
    features = {
        "word_count": len(words),
        "char_count": len(text),
        "unique_words": len(set(words)),
        "avg_word_length": (
            sum(len(w) for w in words) / len(words) if words else 0
        ),
    }

    # URL count
    urls = re.findall(r"https?://\S+", text, re.IGNORECASE)
    features["url_count"] = len(urls)

    # Mention count
    mentions = re.findall(r"@\w+", text)
    features["mention_count"] = len(mentions)

    # First/last words (for quick filtering)
    if words:
        features["first_word"] = words[0]
        features["last_word"] = words[-1]

    return features


def quick_duplicate_check(
    text1: str,
    text2: str,
    length_tolerance: float = 0.1,
) -> bool:
    """
    Quick check if two texts might be duplicates.

    Uses cheap heuristics before expensive SimHash.

    Args:
        text1: First text
        text2: Second text
        length_tolerance: Max relative length difference

    Returns:
        True if texts might be duplicates (needs further check)
    """
    # Empty check
    if not text1 or not text2:
        return text1 == text2

    # Length check
    len1, len2 = len(text1), len(text2)
    if len1 == 0 or len2 == 0:
        return False

    length_ratio = min(len1, len2) / max(len1, len2)
    if length_ratio < (1 - length_tolerance):
        return False

    # First/last character check
    t1_norm = text1.lower().strip()
    t2_norm = text2.lower().strip()

    if t1_norm[:50] != t2_norm[:50]:
        return False

    if t1_norm[-50:] != t2_norm[-50:]:
        return False

    return True
