from itertools import count

from mandor.domain.common.ids import IdPrefix
from mandor.domain.projects.model import Membership, ProjectDeclaration, reconcile
from mandor.domain.repositories.model import RepositorySpec


def _spec(name: str) -> RepositorySpec:
    return RepositorySpec(
        name=name,
        provider="github",
        external_ref=f"owner/{name}",
        role="public",
        default_branch="main",
        working_directory=f"/repos/{name}",
    )


def _declare(*repositories: str) -> ProjectDeclaration:
    return ProjectDeclaration(
        name="example",
        repositories=tuple(_spec(name) for name in repositories),
        memberships=(Membership("claude", "developer"),),
    )


class _Ids:
    def __init__(self) -> None:
        self._numbers = count(1)

    def new(self, prefix: IdPrefix) -> str:
        return f"{prefix}_{next(self._numbers)}"


def test_same_declaration_changes_nothing() -> None:
    ids = _Ids()
    project = reconcile(None, _declare("api", "web"), ids.new)
    assert reconcile(project, _declare("api", "web"), ids.new) == project


def test_removed_repository_is_kept_inactive_and_returns_with_its_id() -> None:
    ids = _Ids()
    before = reconcile(None, _declare("api", "web"), ids.new)
    removed = reconcile(before, _declare("web"), ids.new)
    assert [(b.spec.name, b.active) for b in removed.repositories] == [
        ("api", False),
        ("web", True),
    ]
    assert reconcile(removed, _declare("api", "web"), ids.new) == before


def test_deactivated_project_has_no_roles_and_can_return() -> None:
    ids = _Ids()
    before = reconcile(None, _declare("api"), ids.new)
    inactive = before.deactivated()
    assert (inactive.active, inactive.memberships) == (False, ())
    assert not inactive.repositories[0].active
    assert reconcile(inactive, _declare("api"), ids.new) == before
