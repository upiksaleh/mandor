import secrets

from mandor.domain.common.ids import ENTROPY_BYTES, IdPrefix, format_id


class RandomIdGenerator:
    def new(self, prefix: IdPrefix) -> str:
        return format_id(prefix, secrets.token_bytes(ENTROPY_BYTES))
