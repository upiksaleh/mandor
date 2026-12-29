from collections.abc import Awaitable, Callable

from mandor.domain.workflows.model import Definitions

DefinitionLoader = Callable[[], Awaitable[Definitions]]
