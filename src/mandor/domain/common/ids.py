import base64
from enum import StrEnum

ENTROPY_BYTES = 8
_RANDOM_LENGTH = 12


class IdPrefix(StrEnum):
    APPROVAL = "apr"
    AUDIT = "aud"
    CORRELATION = "cor"
    IDEMPOTENCY = "idem"
    LEASE = "lease"
    OPERATION = "op"
    PROJECT = "prj"
    REGISTRATION = "reg"
    REPOSITORY = "repo"


def format_id(prefix: IdPrefix, entropy: bytes) -> str:
    """Build an ID short enough to type, such as `cor_k3v9x2m7q4ab` (60 random bits)."""
    if len(entropy) != ENTROPY_BYTES:
        raise ValueError(f"an ID needs exactly {ENTROPY_BYTES} random bytes")
    return f"{prefix}_{base64.b32encode(entropy).decode().lower()[:_RANDOM_LENGTH]}"
