import base64
import secrets
from enum import StrEnum
from typing import Protocol

ENTROPY_BYTES = 8
_RANDOM_LENGTH = 12


class IdPrefix(StrEnum):
    APPROVAL = "apr"
    AUDIT = "aud"
    CORRELATION = "cor"
    EVENT = "evt"
    IDEMPOTENCY = "idem"
    LEASE = "lease"
    OPERATION = "op"
    PROJECT = "prj"
    REGISTRATION = "reg"
    REPOSITORY = "repo"
    WORK_ITEM = "wi"


def format_id(prefix: IdPrefix, entropy: bytes) -> str:
    """Build an ID short enough to type, such as `cor_k3v9x2m7q4ab` (60 random bits)."""
    if len(entropy) != ENTROPY_BYTES:
        raise ValueError(f"an ID needs exactly {ENTROPY_BYTES} random bytes")
    return f"{prefix}_{base64.b32encode(entropy).decode().lower()[:_RANDOM_LENGTH]}"


class IdGenerator(Protocol):
    def new(self, prefix: IdPrefix) -> str: ...


class RandomIdGenerator:
    def new(self, prefix: IdPrefix) -> str:
        return format_id(prefix, secrets.token_bytes(ENTROPY_BYTES))
