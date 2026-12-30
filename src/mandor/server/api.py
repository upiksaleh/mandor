from fastapi import APIRouter, Request

from mandor.core.caller import Caller
from mandor.server.agent_requests import AgentRequests
from mandor.server.answers import (
    AgentAnswer,
    OperationAnswer,
    OperationsAnswer,
    ProjectAnswer,
    PromptAnswer,
    ResultAnswer,
)

_MANIFEST_LIMIT = 4 * 1024 * 1024


def agent_api(requests: AgentRequests) -> APIRouter:
    api = APIRouter(prefix="/api/v1")

    @api.post("/bootstrap", max_body_size=_MANIFEST_LIMIT)
    async def bootstrap(request: Request) -> AgentAnswer:
        return await requests.bootstrap(caller_of(request), await request.body())

    @api.get("/project-context")
    async def project_context(request: Request, project: str | None = None) -> ProjectAnswer:
        return await requests.project_context(caller_of(request), project)

    @api.get("/operations")
    async def operations(request: Request) -> OperationsAnswer:
        return await requests.operations(caller_of(request))

    @api.get("/operations/{operation_id}")
    async def operation(request: Request, operation_id: str) -> OperationAnswer:
        return await requests.operation(caller_of(request), operation_id)

    @api.get("/operations/{operation_id}/prompt")
    async def prompt(request: Request, operation_id: str) -> PromptAnswer:
        return await requests.prompt(caller_of(request), operation_id)

    @api.get("/operations/{operation_id}/result")
    async def result(request: Request, operation_id: str) -> ResultAnswer:
        return await requests.result(caller_of(request), operation_id)

    return api


def caller_of(request: Request) -> Caller:
    """Return who asks, which the gate found out."""
    caller: Caller = request.state.caller
    return caller
