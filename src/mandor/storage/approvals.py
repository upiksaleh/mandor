from collections.abc import Sequence
from dataclasses import asdict, fields
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from mandor.core.approvals.model import Approval, ApprovalState, already_settled
from mandor.sdk.workflow_engine import Gate
from mandor.storage.tables import (
    ApprovalRow,
)


class SqlApprovalRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def add(self, approval: Approval) -> None:
        self._session.add(ApprovalRow(**asdict(approval)))

    async def find(self, approval_id: str) -> Approval | None:
        row = await self._session.get(ApprovalRow, approval_id)
        return _to_approval(row) if row else None

    async def latest(self, operation_id: str) -> Approval | None:
        row = await self._session.scalar(
            select(ApprovalRow)
            .where(ApprovalRow.operation_id == operation_id)
            # One made in the same instant as the one it replaces is the one still pending.
            .order_by(
                ApprovalRow.created_at.desc(), (ApprovalRow.state == ApprovalState.PENDING).desc()
            )
            .limit(1)
        )
        return _to_approval(row) if row else None

    async def pending(self, expired_at: datetime | None = None) -> Sequence[Approval]:
        query = select(ApprovalRow).where(ApprovalRow.state == ApprovalState.PENDING)
        if expired_at is not None:
            query = query.where(ApprovalRow.expires_at <= expired_at)
        rows = await self._session.scalars(
            query.order_by(ApprovalRow.created_at, ApprovalRow.approval_id)
        )
        return [_to_approval(row) for row in rows]

    async def save(self, approval: Approval) -> None:
        updated = await self._session.scalar(
            update(ApprovalRow)
            .where(
                ApprovalRow.approval_id == approval.approval_id,
                ApprovalRow.state == ApprovalState.PENDING,
            )
            .values(asdict(approval))
            .returning(ApprovalRow.approval_id)
            .execution_options(synchronize_session=False)
        )
        if updated is None:
            raise already_settled(approval)


def _to_approval(row: ApprovalRow) -> Approval:
    values = {field.name: getattr(row, field.name) for field in fields(Approval)}
    values.update(state=ApprovalState(row.state), gate=Gate(**row.gate) if row.gate else None)
    return Approval(**values)
