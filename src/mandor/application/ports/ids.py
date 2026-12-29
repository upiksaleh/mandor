from typing import Protocol

from mandor.domain.common.ids import IdPrefix


class IdGenerator(Protocol):
    def new(self, prefix: IdPrefix) -> str: ...
