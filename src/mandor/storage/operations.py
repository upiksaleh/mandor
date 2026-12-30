from collections.abc import Collection, Sequence
from dataclasses import asdict, fields

from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from mandor.core.operations.model import (
    IdempotencyRecord,
    Operation,
    OperationChange,
    OperationEvent,
    OperationFailure,
    OperationRun,
    OperationState,
    PromptSnapshot,
    transition_invalid,
)
from mandor.sdk.errors import ErrorCode
from mandor.storage.tables import (
    IdempotencyKeyRow,
    OperationEventRow,
    OperationRow,
    OperationRunRow,
    PromptSnapshotRow,
)


class SqlOperationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def find(self, operation_id: str) -> Operation | None:
        row = await self._session.get(OperationRow, operation_id, populate_existing=True)
        return _to_operation(row) if row else None

    async def latest(
        self,
        limit: int,
        *,
        projects: Collection[str] | None = None,
        state: OperationState | None = None,
    ) -> Sequence[Operation]:
        query = select(OperationRow).order_by(
            OperationRow.created_at.desc(), OperationRow.operation_id
        )
        if projects is not None:
            query = query.where(OperationRow.project.in_(projects))
        if state is not None:
            query = query.where(OperationRow.state == state)
        return [_to_operation(row) for row in await self._session.scalars(query.limit(limit))]

    async def oldest_queued(self) -> Operation | None:
        row = await self._session.scalar(
            select(OperationRow)
            .where(OperationRow.state == OperationState.QUEUED)
            .order_by(OperationRow.created_at, OperationRow.operation_id)
            .limit(1)
        )
        return _to_operation(row) if row else None

    async def save(self, change: OperationChange) -> None:
        operation, event = change.operation, change.event
        failure = operation.failure
        values = {
            "state": operation.state,
            "revision": operation.revision,
            "failure_code": failure and failure.code,
            "failure_message": failure and failure.message,
            "failure_retryable": failure and failure.retryable,
        }
        if event.from_state is None:
            for name in (
                "operation_id",
                "project",
                "repository",
                "agent",
                "workflow",
                "requester",
                "correlation_id",
                "created_at",
                "work_item_id",
            ):
                values[name] = getattr(operation, name)
            await self._session.execute(insert(OperationRow).values(values))
        else:
            # The revision also differs when the state came back to what it was before.
            updated = await self._session.scalar(
                update(OperationRow)
                .where(
                    OperationRow.operation_id == operation.operation_id,
                    OperationRow.state == event.from_state,
                    OperationRow.revision == operation.revision - 1,
                )
                .values(values)
                .returning(OperationRow.operation_id)
                .execution_options(synchronize_session=False)
            )
            if updated is None:
                raise transition_invalid(operation.operation_id, event.from_state, event.to_state)
        await self._session.execute(insert(OperationEventRow).values(asdict(event)))

    async def events(self, operation_id: str) -> Sequence[OperationEvent]:
        rows = await self._session.scalars(
            select(OperationEventRow)
            .where(OperationEventRow.operation_id == operation_id)
            .order_by(OperationEventRow.revision)
        )
        return [
            OperationEvent(
                operation_id=row.operation_id,
                revision=row.revision,
                from_state=OperationState(row.from_state) if row.from_state else None,
                to_state=OperationState(row.to_state),
                occurred_at=row.occurred_at,
            )
            for row in rows
        ]


def _to_operation(row: OperationRow) -> Operation:
    failure = None
    if row.failure_code is not None:
        failure = OperationFailure(
            ErrorCode(row.failure_code), row.failure_message or "", bool(row.failure_retryable)
        )
    return Operation(
        operation_id=row.operation_id,
        project=row.project,
        repository=row.repository,
        agent=row.agent,
        workflow=row.workflow,
        requester=row.requester,
        correlation_id=row.correlation_id,
        created_at=row.created_at,
        state=OperationState(row.state),
        revision=row.revision,
        failure=failure,
        work_item_id=row.work_item_id,
    )


class SqlRunRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def find(self, operation_id: str) -> OperationRun | None:
        row = await self._session.get(OperationRunRow, operation_id)
        return _to_run(row) if row else None

    async def held(self) -> Sequence[OperationRun]:
        rows = await self._session.scalars(
            select(OperationRunRow).where(OperationRunRow.lease_token.is_not(None))
        )
        return [_to_run(row) for row in rows]

    async def save(self, run: OperationRun) -> None:
        await self._session.merge(OperationRunRow(**asdict(run)))


def _to_run(row: OperationRunRow) -> OperationRun:
    return OperationRun(**{field.name: getattr(row, field.name) for field in fields(OperationRun)})


class SqlSnapshotRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def add(self, snapshot: PromptSnapshot) -> None:
        self._session.add(PromptSnapshotRow(**asdict(snapshot)))

    async def find(self, operation_id: str) -> PromptSnapshot | None:
        row = await self._session.get(PromptSnapshotRow, operation_id)
        if row is None:
            return None
        values = {field.name: getattr(row, field.name) for field in fields(PromptSnapshot)}
        # JSON has no tuples.
        values.update(command=tuple(row.command), env=tuple(row.env))
        return PromptSnapshot(**values)


class SqlIdempotencyKeys:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def add(self, record: IdempotencyRecord) -> None:
        self._session.add(IdempotencyKeyRow(**asdict(record)))

    async def find(self, key: str) -> IdempotencyRecord | None:
        row = await self._session.get(IdempotencyKeyRow, key)
        if row is None:
            return None
        return IdempotencyRecord(
            **{field.name: getattr(row, field.name) for field in fields(IdempotencyRecord)}
        )
