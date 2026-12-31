"""Facts about a pull request as seen by the bot."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True, kw_only=True)
class PullFacts:
    number: int
    head: str
    base: str
    target: str
    branch: str
    title: str
    url: str
    author: str
    bot: str
    trusted: bool = False
    draft: bool = False
    fork: bool = False
    closed: bool = False
    merged: bool = False
    mergeable: bool | None = True
    behind: bool = False
    tree: str = ""
    parents: tuple[str, ...] = ()
    expected_tree: str = ""
    """Tree of the host's trial merge for exactly this base and head."""
    files: tuple[str, ...] = ()
    """Includes both names of a rename. Empty when the list is incomplete."""
    labels: tuple[tuple[str, str, int], ...] = ()
    """Current labels, with the login and event ID of whoever applied them."""
    reviews: tuple[tuple[str, str, str, int], ...] = ()
    """Login, verdict, commit and review ID, in chronological order."""
    checks: tuple[tuple[str, str], ...] = ()
    """Check name and conclusion, or pending."""
    bots: tuple[tuple[str, str], ...] = ()
    """Configured bot names and their logins."""
