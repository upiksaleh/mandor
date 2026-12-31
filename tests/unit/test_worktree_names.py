"""How the folder of a worktree is called, whatever somebody wrote as a title."""

from itertools import islice

import pytest

from mandor.core.worktrees.naming import name_problems, numbered, work_item_name

DEFAULT = "{{ repository.name }}/{{ work_item.number }}-{{ work_item.slug }}"


def _name(title: str, template: str = DEFAULT, external_ref: str = "owner/app#12") -> str:
    return work_item_name(
        template, project="example", repository="app", external_ref=external_ref, title=title
    )


@pytest.mark.parametrize(
    ("title", "slug"),
    [
        ("Export fails for empty lists", "export-fails-for-empty-lists"),
        ("feat: add `--json` (again)", "feat-add-json-again"),
        ("Café à la carte", "cafe-a-la-carte"),
        ("../../../etc/passwd", "etc-passwd"),
        ("..", "untitled"),
        ("🎉🎉", "untitled"),
        ("!?/\\:*", "untitled"),
        ("", "untitled"),
        ("-rf ~", "rf"),
        ("a\0b\nc", "a-b-c"),
        # Cut to 40 characters, and not in the middle of a pair of hyphens.
        ("x" * 39 + " yy", "x" * 39),
        ("word " * 20, "word-word-word-word-word-word-word-word"),
    ],
)
def test_name_stays_in_its_folder(title: str, slug: str) -> None:
    assert _name(title) == f"app/12-{slug}"


def test_number_comes_from_what_people_call_the_item() -> None:
    assert _name("x", external_ref="ABC-123") == "app/abc-123-x"
    assert _name("x", external_ref="owner/app#../3") == "app/3-x"


def test_template_can_be_anything_that_leads_to_a_name() -> None:
    assert name_problems(DEFAULT) == []
    template = "{{ project.name }}-{{ work_item.number }}"
    assert name_problems(template) == []
    assert _name("x", template) == "example-12"


@pytest.mark.parametrize(
    ("template", "problem"),
    [
        ("{{ work_item.title }}", "line 1: unknown variable work_item.title"),
        ("{{ operation.id }}", "unknown variable operation"),
        ("{{ work_item.slug", "line 1: "),
        ("/{{ work_item.slug }}", "a worktree cannot be called '/t'"),
        ("../{{ work_item.slug }}", "a worktree cannot be called '../t'"),
        ("a//{{ work_item.slug }}", "a worktree cannot be called 'a//t'"),
        ("  ", "a worktree cannot be called ''"),
    ],
)
def test_template_that_leads_elsewhere_is_refused(template: str, problem: str) -> None:
    [found] = name_problems(template)
    assert found.startswith(problem)


def test_name_that_is_taken_gets_a_number() -> None:
    assert list(islice(numbered("app/12-x", ()), 3)) == ["app/12-x", "app/12-x-2", "app/12-x-3"]
    assert next(numbered("app/12-x", {"app/12-x", "app/12-x-2"})) == "app/12-x-3"
