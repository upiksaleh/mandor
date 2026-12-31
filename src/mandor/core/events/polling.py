from collections.abc import Sequence

from mandor.core.clock import Clock
from mandor.core.events.model import Event, RepositoryReading
from mandor.core.events.service import EventService
from mandor.core.ids import IdGenerator, IdPrefix
from mandor.core.unit_of_work import UnitOfWorkFactory
from mandor.sdk.errors import MandorError
from mandor.sdk.event_source import EventSource


class EventPolling:
    """Asks a source what happened, and stores that together with where to go on.

    Never keeps a transaction open while it waits for a source.
    """

    def __init__(
        self,
        unit_of_work: UnitOfWorkFactory,
        events: EventService,
        clock: Clock,
        ids: IdGenerator,
    ) -> None:
        self._unit_of_work = unit_of_work
        self._events = events
        self._clock = clock
        self._ids = ids

    async def repositories(self, name: str, source: EventSource) -> Sequence[str]:
        """Return what to ask a source about, and forget how far mandor had read everything else.

        Whoever uses a repository again after a while does not want to start all the work that
        was asked for in between.
        """
        used: dict[str, str] = {}
        async with self._unit_of_work() as uow:
            for project in await uow.projects.list() if source.polls else ():
                for binding in project.repositories:
                    if project.active and binding.active and binding.spec.provider == name:
                        # Capitals make no difference, so nobody is asked twice.
                        used.setdefault(
                            binding.spec.external_ref.casefold(), binding.spec.external_ref
                        )
            await uow.readings.keep(name, used.keys())
            await uow.commit()
        return list(used.values())

    async def poll(self, name: str, source: EventSource, repository_ref: str) -> Sequence[Event]:
        """Store what happened in a repository since the last time, and return what is new."""
        key = repository_ref.casefold()
        async with self._unit_of_work() as uow:
            last = await uow.readings.find(name, key)
        cursor, read_at = (last.cursor, last.read_at) if last else (None, None)
        try:
            polled = await source.poll(repository_ref, cursor)
        except MandorError as error:
            await self._save(RepositoryReading(name, key, cursor, read_at, error.message))
            raise
        async with self._unit_of_work() as uow:
            stored = [
                await self._events.store(uow, name, incoming, self._ids.new(IdPrefix.CORRELATION))
                for incoming in polled.events
            ]
            await uow.readings.save(
                RepositoryReading(name, key, polled.cursor, self._clock.now(), None)
            )
            await uow.commit()
        return [event for event in stored if event]

    async def _save(self, reading: RepositoryReading) -> None:
        async with self._unit_of_work() as uow:
            await uow.readings.save(reading)
            await uow.commit()
