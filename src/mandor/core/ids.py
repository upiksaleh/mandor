import base64
import secrets
import uuid
from enum import StrEnum
from typing import Protocol

ENTROPY_BYTES = 8
_RANDOM_LENGTH = 12


class IdPrefix(StrEnum):
    ACTION = "act"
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
    RESOURCE = "res"
    RESOURCE_RUN = "run"
    TURN = "turn"
    WORK_ITEM = "wi"
    WORKTREE = "wt"


def format_id(prefix: IdPrefix, entropy: bytes) -> str:
    """Build an ID short enough to type, such as `cor_k3v9x2m7q4ab` (60 random bits)."""
    if len(entropy) != ENTROPY_BYTES:
        raise ValueError(f"an ID needs exactly {ENTROPY_BYTES} random bytes")
    return f"{prefix}_{base64.b32encode(entropy).decode().lower()[:_RANDOM_LENGTH]}"


class IdGenerator(Protocol):
    def new(self, prefix: IdPrefix) -> str: ...

    def token(self) -> str:
        """Return a secret that proves who somebody is. An ID is too short for that."""
        ...

    def uuid(self) -> str:
        """Return an ID in the form that other programs ask for."""
        ...


class RandomIdGenerator:
    def new(self, prefix: IdPrefix) -> str:
        return format_id(prefix, secrets.token_bytes(ENTROPY_BYTES))

    def token(self) -> str:
        # The prefix lets tools that look for leaked secrets recognize it.
        return f"mandor_{secrets.token_urlsafe(32)}"

    def uuid(self) -> str:
        return str(uuid.uuid4())
