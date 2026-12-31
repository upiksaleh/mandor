from dataclasses import replace
from typing import TYPE_CHECKING
from urllib.parse import quote

from pydantic import BaseModel, RootModel

from mandor.plugins.github.events import IssueEvents, Pull, check_runs
from mandor.plugins.github.reviews import INSIDERS, Reviews, name_of
from mandor.sdk import ErrorCode, MandorError, PullFacts

if TYPE_CHECKING:
    from mandor.plugins.github.api import GitHubApi


class _Number(BaseModel):
    number: int


class Numbers(RootModel[list[_Number]]):
    pass


class _Details(Pull):
    draft: bool
    state: str
    merged: bool
    mergeable: bool | None
    changed_files: int


class _Comparison(BaseModel):
    behind_by: int


class _File(BaseModel):
    filename: str
    previous_filename: str | None = None


class _Files(RootModel[list[_File]]):
    pass


class _Sha(BaseModel):
    sha: str


class _Reference(BaseModel):
    object: _Sha


class _Commit(BaseModel):
    tree: _Sha
    parents: list[_Sha]


class Merged(BaseModel):
    merged: bool = False


async def branch_sha(api: "GitHubApi", repository: str, branch: str) -> str:
    # A pull request can keep reporting the old base for minutes after a merge.
    if not branch or branch in (".", ".."):
        raise MandorError(ErrorCode.RESOURCE_PROVIDER_UNAVAILABLE, "missing pull request base")
    ref = await api.request(
        repository, "GET", f"/git/ref/heads/{quote(branch, safe='')}", _Reference
    )
    if not ref:
        raise MandorError(ErrorCode.RESOURCE_NOT_FOUND, f"cannot find {branch} in {repository}")
    return ref.object.sha


async def facts(
    api: "GitHubApi",
    repository: str,
    number: int,
    *,
    files: bool,
    labels: bool,
    bots: tuple[tuple[str, str], ...],
) -> PullFacts:
    path = f"/pulls/{number}"
    pr = await api.request(repository, "GET", path, _Details)
    if not pr:
        raise MandorError(ErrorCode.RESOURCE_NOT_FOUND, f"no pull request {repository}#{number}")
    head, base = pr.head.sha, pr.base.sha
    fork = not pr.head.repo or pr.head.repo.full_name.casefold() != repository.casefold()
    bot = await api.login()
    basic = PullFacts(
        number=number,
        head=head,
        base=base,
        target=pr.base.ref,
        branch=pr.head.ref,
        title=pr.title,
        url=pr.html_url,
        author=name_of(pr.user),
        trusted=pr.author_association in INSIDERS,
        bot=bot,
        draft=pr.draft,
        fork=fork,
        closed=pr.state != "open",
        merged=pr.merged,
        mergeable=pr.mergeable,
        bots=bots,
    )
    if basic.closed or fork or pr.draft:
        return basic
    names: list[str] = []
    if files and pr.changed_files <= 3000:
        changes = [change async for change in api.entries(repository, path + "/files", _Files)]
        if len(changes) == pr.changed_files:
            for change in changes:
                names.append(change.filename)
                if change.previous_filename:
                    names.append(change.previous_filename)
    actors: dict[str, tuple[str, int]] = {}
    if labels and pr.labels:
        async for event in api.entries(repository, f"/issues/{number}/events", IssueEvents):
            if event.label:
                key = event.label.name.casefold()
                if event.event == "labeled" and event.actor:
                    actors[key] = event.actor.login, event.id
                elif event.event in ("unlabeled", "labeled"):
                    actors.pop(key, None)
    applied = tuple(
        (label.name, *actors[label.name.casefold()])
        for label in pr.labels
        if label.name.casefold() in actors
    )
    reviews = tuple(
        [
            (review.author, review.state, review.commit_id or "", review.id)
            async for review in api.entries(repository, path + "/reviews", Reviews)
            if review.user
        ]
    )
    checks = tuple(
        (run.name, run.conclusion if run.status == "completed" and run.conclusion else "pending")
        for run in await check_runs(api, repository, head)
    )
    base = await branch_sha(api, repository, pr.base.ref)
    comparison = await api.request(repository, "GET", f"/compare/{base}...{head}", _Comparison)
    if not comparison:
        raise MandorError(
            ErrorCode.RESOURCE_PROVIDER_UNAVAILABLE, "cannot compare the pull request with its base"
        )
    expected = ""
    if comparison.behind_by and pr.mergeable:
        ref = await api.request(repository, "GET", f"/git/ref/pull/{number}/merge", _Reference)
        trial = (
            await api.request(repository, "GET", f"/git/commits/{ref.object.sha}", _Commit)
            if ref
            else None
        )
        if trial and [p.sha for p in trial.parents] == [base, head]:
            expected = trial.tree.sha
    commit = await api.request(repository, "GET", f"/git/commits/{head}", _Commit)
    return replace(
        basic,
        base=base,
        tree=commit.tree.sha if commit else "",
        parents=tuple(p.sha for p in commit.parents) if commit else (),
        expected_tree=expected,
        labels=applied,
        files=tuple(names),
        reviews=reviews,
        checks=checks,
        behind=comparison.behind_by > 0,
    )
