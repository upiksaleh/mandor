from starlette.requests import Request
from starlette.types import ASGIApp, Receive, Scope, Send
from structlog.typing import FilteringBoundLogger

from mandor.core.agents.service import AgentService
from mandor.core.caller import agent_caller
from mandor.core.ids import IdGenerator, IdPrefix
from mandor.sdk.errors import MandorError
from mandor.server.errors import answer_with

WEBHOOKS = "/webhooks/"


class TokenGate:
    """Lets nobody in without the token of an agent, and tells the others who is asking.

    Only webhooks pass, because they are signed instead. Whatever is added to the server later is
    closed as well, until somebody opens it here.
    """

    def __init__(
        self, app: ASGIApp, agents: AgentService, ids: IdGenerator, log: FilteringBoundLogger
    ) -> None:
        self._app = app
        self._agents = agents
        self._ids = ids
        self._log = log

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"].startswith(WEBHOOKS):
            await self._app(scope, receive, send)
            return
        request = Request(scope)
        correlation_id = self._ids.new(IdPrefix.CORRELATION)
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        try:
            agent = await self._agents.authenticate(token if scheme.lower() == "bearer" else "")
        except MandorError as error:
            self._log.warning(
                "agent_refused", error=error.code, path=scope["path"], correlation_id=correlation_id
            )
            answer = answer_with(error, correlation_id)
            answer.headers["WWW-Authenticate"] = "Bearer"
            await answer(scope, receive, send)
            return
        request.state.caller = agent_caller(agent.name, correlation_id)
        await self._app(scope, receive, send)
