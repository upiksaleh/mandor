import asyncio
import sys
from collections.abc import Sequence
from typing import Annotated

import typer

from mandor.application.commands.approvals import DecideApproval
from mandor.application.handlers.approvals import subject
from mandor.application.queries.approvals import ApprovalReview, PendingApproval
from mandor.domain.common.errors import ErrorCode, MandorError
from mandor.interfaces.cli.context import container_of
from mandor.interfaces.cli.terminal import plain

approval_app = typer.Typer(help="Decide what operations wait for.", no_args_is_help=True)


@approval_app.command("list")
def list_approvals(ctx: typer.Context) -> None:
    """Show every pending approval: ID, operation, project, workflow, subject, and expiry."""

    async def run() -> Sequence[PendingApproval]:
        async with container_of(ctx).application() as application:
            return await application.approvals.pending()

    lines = [
        f"{found.approval.approval_id}  {found.operation.operation_id}  "
        f"{found.operation.project}  {found.operation.workflow}  "
        f"{plain(subject(found.approval))}  "
        f"expires {found.approval.expires_at.isoformat(timespec='seconds')}"
        for found in asyncio.run(run())
    ]
    typer.echo("\n".join(lines) or "no pending approvals")


@approval_app.command()
def approve(
    ctx: typer.Context,
    approval: str,
    yes: Annotated[bool, typer.Option("--yes", help="Do not ask for confirmation.")] = False,
) -> None:
    """Show what would be approved, ask for confirmation, and let the operation go on."""

    async def run() -> ApprovalReview:
        async with container_of(ctx).application() as application:
            return await application.approvals.review(approval)

    review = asyncio.run(run())
    operation = review.operation
    typer.echo(f"approval {approval} {plain(subject(review.approval))}")
    typer.echo(f"operation: {operation.operation_id}, workflow {operation.workflow}")
    typer.echo(f"project: {operation.project}, repository {operation.repository}")
    typer.echo("\n".join(plain(line) for line in review.lines))
    if not yes:
        if not sys.stdin.isatty():
            raise MandorError(
                ErrorCode.APPROVAL_REQUIRED,
                "cannot ask for confirmation without a terminal; nothing was approved. "
                "Pass --yes to approve without a question",
            )
        typer.confirm("Approve?", abort=True)
    _decide(ctx, approval, approve=True, evidence=review.evidence)
    typer.echo(f"approved {approval}; {operation.operation_id} is queued")


@approval_app.command()
def reject(ctx: typer.Context, approval: str) -> None:
    """Reject, which cancels the operation for good."""
    _decide(ctx, approval, approve=False)
    typer.echo(f"rejected {approval}; its operation is cancelled")


def _decide(
    ctx: typer.Context, approval: str, *, approve: bool, evidence: str | None = None
) -> None:
    container = container_of(ctx)

    async def run() -> None:
        async with container.application() as application:
            await application.decide_approval.handle(
                DecideApproval(
                    approval_id=approval,
                    approve=approve,
                    channel="cli",
                    requester=container.requester,
                    correlation_id=container.correlation_id,
                    evidence=evidence,
                )
            )

    asyncio.run(run())
