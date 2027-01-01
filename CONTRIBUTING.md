# Contributing

## Set up

You need [uv](https://docs.astral.sh/uv/), git, and [Spec Kit](https://github.com/github/spec-kit), because the tests run the real `specify` command. No agent is needed: the tests bring their own.

```sh
uv tool install specify-cli==1.4.5
uv sync
uv run mandor --help
```

## Check your change

CI runs the same commands on Python 3.12 and 3.14:

```sh
uv lock --check
uv run ruff format --check .
uv run ruff check .
uv run pyright
uv run pytest -n auto --dist worksteal
sh scripts/check-wheel.sh
sh scripts/check-run-as.sh
```

`check-wheel.sh` runs the commands of the [quick start](docs/operations/quick-start.md) and of the [guide for pull requests](docs/operations/issue-to-pull-request.md) as they are written there. The last one needs Docker: it checks agents that run as another system user, in a container that has one.

## Where things go

[Architecture](docs/architecture/overview.md) explains the packages. To find the right file:

| To change | Look in |
| --- | --- |
| a rule, such as which states may follow each other | `src/mandor/core/<feature>/model.py` |
| what happens when somebody asks for something | `src/mandor/core/<feature>/service.py`; for operations, the module of the use case |
| a command | `src/mandor/cli/`, one file per group. It reads the input, calls a service, and prints |
| what agents can ask | `src/mandor/server/agent_requests.py` and `answers.py`, then the tool in `mcp.py` and the route in `api.py`. `tests/fixtures/mcp-tools.json` holds the tools as agents know them |
| a table or a query | `src/mandor/storage/`, with a new file in `migrations/versions/` when the schema changes |
| a key of `mandor.yaml` | `src/mandor/config/models.py` |
| a workflow engine, a runner, a publisher, an event source, a resource provider, or a code host | `src/mandor/plugins/`, or [a package of your own](docs/plugin-api/write-a-plugin.md) |
| how mandor talks to GitHub | `src/mandor/plugins/github/api.py`, and nowhere else. `identities.py` next to it knows how each identity signs in. `tests/fake_github.py` is the GitHub of the tests |
| what plugins may rely on | `src/mandor/sdk/` |

`tests/unit/test_imports.py` holds the table of who may import whom. When it refuses an import, the code usually belongs in another package.

## Commits

- Write [Conventional Commits](https://www.conventionalcommits.org/), such as `feat(approvals): let approvals expire`. The body says why.
- Keep a change of behaviour and a refactoring in separate commits.
- Describe what users notice in `CHANGELOG.md`, under `Unreleased`.
