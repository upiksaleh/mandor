from collections.abc import Callable, Generator
from contextlib import contextmanager

from structlog.typing import FilteringBoundLogger

from mandor.app import Application
from mandor.core.agents.model import AgentManifest
from mandor.core.caller import Caller
from mandor.sdk.errors import MandorError
from mandor.server.answers import (
    AgentAnswer,
    OperationAnswer,
    OperationsAnswer,
    ProjectAnswer,
    PromptAnswer,
    ResultAnswer,
)


class AgentRequests:
    """Everything an agent can ask for, whichever way it asks. Each request is logged once.

    Apart from what an agent says about itself, it changes nothing.
    """

    def __init__(
        self,
        application: Application,
        read_manifest: Callable[[bytes], AgentManifest],
        log: FilteringBoundLogger,
    ) -> None:
        self._application = application
        self._read_manifest = read_manifest
        self._log = log

    async def bootstrap(self, caller: Caller, manifest: bytes) -> AgentAnswer:
        with self._logged("bootstrap", caller) as agent:
            described = self._read_manifest(manifest)
            return AgentAnswer.of(await self._application.agents.register(agent, described, caller))

    async def project_context(self, caller: Caller, project: str | None) -> ProjectAnswer:
        with self._logged("project_context", caller) as agent:
            return ProjectAnswer.of(await self._application.projects.context(agent, project))

    async def operations(self, caller: Caller) -> OperationsAnswer:
        with self._logged("operations", caller):
            found = await self._application.operations.list(caller)
            return OperationsAnswer(operations=tuple(map(OperationAnswer.of, found)))

    async def operation(self, caller: Caller, operation_id: str) -> OperationAnswer:
        with self._logged("operation", caller):
            return OperationAnswer.of(
                await self._application.operations.overview(operation_id, caller)
            )

    async def prompt(self, caller: Caller, operation_id: str) -> PromptAnswer:
        with self._logged("prompt", caller):
            return PromptAnswer.of(await self._application.operations.prompt(operation_id, caller))

    async def result(self, caller: Caller, operation_id: str) -> ResultAnswer:
        with self._logged("result", caller):
            return ResultAnswer.of(await self._application.operations.status(operation_id, caller))

    @contextmanager
    def _logged(self, request: str, caller: Caller) -> Generator[str]:
        """Yield the name of the agent."""
        if caller.agent is None:
            raise ValueError("only agents ask here")
        log = self._log.bind(
            agent=caller.agent, request=request, correlation_id=caller.correlation_id
        )
        try:
            yield caller.agent
        except MandorError as error:
            log.warning("agent_request_refused", error=error.code)
            raise
        log.info("agent_request")
