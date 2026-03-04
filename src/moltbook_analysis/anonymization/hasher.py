"""
Consistent hashing for anonymization.

Provides deterministic hashing for identity preservation.
"""

import hashlib
import hmac


class ConsistentHasher:
    """
    HMAC-SHA256 based consistent hasher.

    Features:
    - Deterministic: same input always produces same output
    - Secure: HMAC prevents rainbow table attacks
    - Configurable: salt can be changed for different datasets
    """

    def __init__(self, salt: str, algorithm: str = "sha256") -> None:
        """
        Initialize the hasher.

        Args:
            salt: Salt for HMAC (should be kept secret and consistent)
            algorithm: Hash algorithm (default sha256)
        """
        self.salt = salt.encode("utf-8")
        self.algorithm = algorithm

    def hash(self, value: str) -> str:
        """
        Hash a value using HMAC.

        Args:
            value: Value to hash

        Returns:
            Hex-encoded hash
        """
        return hmac.new(
            self.salt,
            value.encode("utf-8"),
            self.algorithm,
        ).hexdigest()

    def hash_short(self, value: str, length: int = 8) -> str:
        """
        Get a shortened hash.

        Args:
            value: Value to hash
            length: Number of characters to return

        Returns:
            Truncated hex hash
        """
        return self.hash(value)[:length]

    def hash_with_prefix(self, value: str, prefix: str = "hash") -> str:
        """
        Hash with a type prefix.

        Args:
            value: Value to hash
            prefix: Prefix for the hash

        Returns:
            Prefixed hash (e.g., "hash:abc123")
        """
        return f"{prefix}:{self.hash_short(value)}"

    def verify(self, value: str, hash_value: str) -> bool:
        """
        Verify a value against its hash.

        Args:
            value: Original value
            hash_value: Hash to verify against

        Returns:
            True if hash matches
        """
        # Handle prefixed hashes
        if ":" in hash_value:
            _, hash_value = hash_value.split(":", 1)

        computed = self.hash(value)

        # Compare with potentially truncated hash
        if len(hash_value) < len(computed):
            computed = computed[: len(hash_value)]

        return hmac.compare_digest(computed, hash_value)
