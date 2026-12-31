"""Reviews of pull requests, for whoever asks for them and for the events they lead to."""

from typing import TYPE_CHECKING

from pydantic import AwareDatetime, BaseModel, RootModel

from mandor.sdk import ReviewComment

if TYPE_CHECKING:
    from mandor.plugins.github.api import GitHubApi

INSIDERS = ("OWNER", "MEMBER", "COLLABORATOR")
"""What GitHub calls people with a say in a repository."""


class User(BaseModel):
    login: str
    type: str = "User"
    """`Bot` for an App."""


def name_of(user: User | None) -> str:
    """Return the name GitHub shows, also when the account is gone."""
    return user.login if user else "ghost"


def lines_of(text: str | None) -> str:
    """Return a text from the website, which ends its lines like Windows does."""
    return (text or "").replace("\r\n", "\n")


class ListedReview(BaseModel):
    id: int
    user: User | None
    body: str | None
    state: str
    author_association: str
    commit_id: str | None = None
    submitted_at: AwareDatetime | None = None
    """Missing while somebody still works on the review."""

    @property
    def author(self) -> str:
        return f"github:{name_of(self.user)}"

    @property
    def is_by_insider(self) -> bool:
        return self.author_association in INSIDERS


class Reviews(RootModel[list[ListedReview]]):
    pass


class _Comment(BaseModel):
    path: str
    line: int | None = None
    original_line: int | None = None
    body: str


class _Comments(RootModel[list[_Comment]]):
    pass


async def comments_of(
    api: "GitHubApi", repository: str, number: int, review: ListedReview
) -> tuple[ReviewComment, ...]:
    """Return what a review says about single lines."""
    path = f"/pulls/{number}/reviews/{review.id}/comments"
    return tuple(
        [
            # A line that is gone by now only has its number from the time of the review.
            ReviewComment(path=c.path, line=c.line or c.original_line, body=lines_of(c.body))
            async for c in api.entries(repository, path, _Comments)
        ]
    )
