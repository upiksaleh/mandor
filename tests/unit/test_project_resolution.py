import pytest

from mandor.domain.common.errors import ErrorCode, MandorError
from mandor.domain.identity.model import AgentClient, AgentManifest
from mandor.domain.projects.model import Membership, Project
from mandor.domain.projects.resolution import TargetRequest, resolve_target
from mandor.domain.repositories.model import RepositoryBinding, RepositorySpec


def _project(name: str, repositories: tuple[str, ...], **roles: str) -> Project:
    return Project(
        project_id=f"prj_{name}",
        name=name,
        repositories=tuple(
            RepositoryBinding(
                f"repo_{repository}",
                RepositorySpec(repository, "github", f"owner/{repository}", "public", "main", "/r"),
            )
            for repository in repositories
        ),
        memberships=tuple(Membership(agent, role) for agent, role in sorted(roles.items())),
    )


PROJECTS = {
    project.name: project
    for project in (
        _project("one", ("app",), claude="developer", codex="reviewer"),
        _project("crowded", ("api", "web"), claude="developer", codex="developer"),
        _project("foreign", ("app",), stranger="developer"),
        _project("bare", (), claude="developer"),
        _project("retired", ("app",), claude="developer").deactivated(),
    )
}


def _agents(**defaults: str | None) -> dict[str, AgentClient]:
    return {
        name: AgentClient(name=name, manifest=AgentManifest(client="cli"), default_project=default)
        for name, default in ({"claude": None, "codex": None} | defaults).items()
    }


def _resolve(
    agents: dict[str, AgentClient] | None = None,
    *,
    project: str | None = None,
    repository: str | None = None,
    agent: str | None = None,
) -> tuple[str, str, str]:
    target = resolve_target(
        TargetRequest(role="developer", project=project, repository=repository, agent=agent),
        PROJECTS,
        agents or _agents(),
    )
    return target.project.name, target.repository.spec.name, target.agent.name


def test_the_only_repository_and_agent_are_used() -> None:
    assert _resolve(project="one") == ("one", "app", "claude")


def test_named_project_wins_over_the_default() -> None:
    agents = _agents(claude="crowded")
    assert _resolve(agents, project="one", agent="claude") == ("one", "app", "claude")
    assert _resolve(agents, agent="claude", repository="web") == ("crowded", "web", "claude")


def test_named_repository_and_agent_are_used() -> None:
    assert _resolve(project="crowded", repository="api", agent="codex") == (
        "crowded",
        "api",
        "codex",
    )


@pytest.mark.parametrize(
    ("request_", "code"),
    [
        ({}, ErrorCode.PROJECT_CONTEXT_REQUIRED),
        ({"repository": "app"}, ErrorCode.PROJECT_CONTEXT_REQUIRED),
        ({"agent": "claude", "repository": "app"}, ErrorCode.PROJECT_CONTEXT_REQUIRED),
        ({"project": "absent"}, ErrorCode.PROJECT_NOT_FOUND),
        ({"project": "retired"}, ErrorCode.PROJECT_NOT_FOUND),
        ({"project": "one", "agent": "absent"}, ErrorCode.AGENT_NOT_REGISTERED),
        ({"project": "foreign"}, ErrorCode.AGENT_NOT_REGISTERED),
        ({"project": "one", "agent": "codex"}, ErrorCode.PROJECT_ACCESS_DENIED),
        ({"project": "foreign", "agent": "claude"}, ErrorCode.PROJECT_ACCESS_DENIED),
        ({"project": "crowded", "repository": "api"}, ErrorCode.AGENT_REQUIRED),
        ({"project": "crowded", "agent": "claude"}, ErrorCode.REPOSITORY_REQUIRED),
        ({"project": "one", "repository": "absent"}, ErrorCode.REPOSITORY_REQUIRED),
        ({"project": "bare"}, ErrorCode.REPOSITORY_REQUIRED),
    ],
)
def test_unclear_or_forbidden_request_is_refused(request_: dict[str, str], code: ErrorCode) -> None:
    with pytest.raises(MandorError) as caught:
        resolve_target(TargetRequest(role="developer", **request_), PROJECTS, _agents())
    assert caught.value.code is code


def test_no_agent_with_the_role_is_refused() -> None:
    with pytest.raises(MandorError, match="no agent has role tester") as caught:
        resolve_target(TargetRequest(role="tester", project="one"), PROJECTS, _agents())
    assert caught.value.code is ErrorCode.AGENT_REQUIRED


def test_denied_project_does_not_fall_back_to_the_default() -> None:
    with pytest.raises(MandorError) as caught:
        _resolve(_agents(claude="one"), project="foreign", agent="claude")
    assert caught.value.code is ErrorCode.PROJECT_ACCESS_DENIED


@pytest.mark.parametrize(
    ("default", "code"),
    [("foreign", ErrorCode.PROJECT_ACCESS_DENIED), ("retired", ErrorCode.PROJECT_NOT_FOUND)],
)
def test_default_project_does_not_replace_a_lost_role(default: str, code: ErrorCode) -> None:
    with pytest.raises(MandorError) as caught:
        _resolve(_agents(claude=default), agent="claude")
    assert caught.value.code is code
