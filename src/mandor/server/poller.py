import asyncio
from collections.abc import Mapping

from structlog.typing import FilteringBoundLogger

from mandor.core.events.polling import EventPolling
from mandor.sdk.errors import MandorError
from mandor.sdk.event_source import EventSource

_PAUSE_SECONDS = 30


class Poller:
    """Asks for events again and again, where nobody can send them to this computer."""

    def __init__(
        self,
        polling: EventPolling,
        sources: Mapping[str, EventSource],
        log: FilteringBoundLogger,
    ) -> None:
        self._polling = polling
        self._sources = sources
        self._log = log
        self._reported: dict[tuple[str, str], str] = {}

    async def run(self) -> None:
        """Go on until this is cancelled, unless no source has to be asked."""
        while True:
            # shortcut: one repository after the other, so one that does not answer delays the
            # rest by up to a minute; ask them side by side once there are dozens.
            for name, source in self._sources.items():
                for repository in await self._polling.repositories(name, source):
                    await self._ask(name, source, repository)
            if not any(source.polls for source in self._sources.values()):
                return
            await asyncio.sleep(_PAUSE_SECONDS)

    async def _ask(self, name: str, source: EventSource, repository: str) -> None:
        log = self._log.bind(source=name, repository=repository)
        try:
            events = await self._polling.poll(name, source, repository)
        except MandorError as error:
            # Once is enough, because this goes on until somebody or something changes.
            if self._reported.get((name, repository)) != error.message:
                log.warning("poll_failed", error=error.code, reason=error.message)
            self._reported[name, repository] = error.message
            return
        if self._reported.pop((name, repository), None):
            log.info("poll_works_again")
        for event in events:
            log.info(
                "event_received",
                event_id=event.event_id,
                event_type=event.event_type,
                correlation_id=event.correlation_id,
            )
