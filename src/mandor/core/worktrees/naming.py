"""How the folder of a worktree is called: after the work, so that people recognize it."""

import re
import unicodedata
from collections.abc import Collection, Iterator, Mapping
from itertools import chain, count

from mandor.core.workflows.model import Fields
from mandor.core.workflows.prompts import render, template_problems
from mandor.sdk.errors import ErrorCode, MandorError

NAME_FIELDS: Mapping[str, Fields] = {
    "project": ("name",),
    "repository": ("name",),
    "work_item": ("number", "slug"),
}
_SLUG_LENGTH = 40


def name_problems(template: str) -> list[str]:
    """Find what is wrong with a template before there is anything to name."""
    problems = template_problems(template, NAME_FIELDS)
    if not problems:
        try:
            work_item_name(template, project="p", repository="r", external_ref="o/r#1", title="t")
        except MandorError as error:
            problems.append(error.message)
    return problems


def work_item_name(
    template: str, *, project: str, repository: str, external_ref: str, title: str
) -> str:
    """Fill in a template. Whatever a title says, the name stays within its folder."""
    number = _slug(external_ref.rpartition("#")[2])
    name = render(
        template,
        {
            "project": {"name": project},
            "repository": {"name": repository},
            "work_item": {"number": number, "slug": _slug(title)},
        },
        "the name of a worktree",
    ).strip()
    parts = name.split("/")
    if any(part.strip() in ("", ".", "..") for part in parts) or "\0" in name:
        raise MandorError(
            ErrorCode.CONFIG_INVALID,
            f"a worktree cannot be called {name!r}: it needs a name in the folder of worktrees",
        )
    return name


def numbered(name: str, taken: Collection[str]) -> Iterator[str]:
    """Return the name, and then the same with numbers, as long as nothing else has it."""
    candidates = chain([name], (f"{name}-{number}" for number in count(2)))
    return (candidate for candidate in candidates if candidate not in taken)


def _slug(text: str) -> str:
    """Return what is left of a text when only `a-z`, `0-9`, and `-` may stay."""
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    words = re.sub(r"[^a-z0-9]+", "-", plain).strip("-")
    return words[:_SLUG_LENGTH].strip("-") or "untitled"
