# Changelog

## Unreleased

### Upgrade notes

- Run `mandor db migrate` to add the tables for agents, operations, their runs, approvals, events, and resources.
- An agent that is already registered gets a token with `mandor agent register <agent> --new-token`. It only needs one to ask mandor by itself.
- An agent profile whose `env` names a `MANDOR_` variable is refused now. It was never passed on.
- Install mandor again if you installed it from a clone with `--editable`, because the command starts in another module now: `uv tool install --editable --reinstall <path to the clone>`.
- `plugins.enabled` names the plugins that run in addition to the built-in ones. It had no effect before, and a name that is not installed is refused now.

### Added

- `mandor init` writes a starting `mandor.yaml`, and `mandor config validate` checks it.
- `mandor db migrate` creates the SQLite database or brings it up to date.
- `mandor project list` and `mandor project show` display the projects, repositories, and agent roles declared in `mandor.yaml`.
- `mandor doctor` checks the configuration, database, git, and repository clones without changing anything.
- `mandor agent register`, `list`, and `inspect` keep track of agents, and `mandor project set-default` chooses the project an agent works on when none is named.
- Workflows, prompts, and agent profiles are files in `.mandor/`. `mandor init` writes examples, `mandor config validate` and `mandor doctor` check them, and `mandor workflow list` and `inspect` show them.
- `mandor workflow run` and `mandor operation start` queue an operation with a snapshot of its prompt. `mandor operation list`, `mandor operation status`, and `mandor audit show` follow it.
- `mandor worker run` runs queued operations one at a time, each in a git worktree of its own. `mandor operation status` shows the worktree, the uncommitted files, and the last output of the agent.
- `mandor operation cancel` stops an operation, and `mandor operation resume` continues a failed one in the same worktree.
- Workflows with several steps and agents run on Spec Kit 1.4.5 or newer. `mandor init` writes the example `feature`, in which a second agent reviews the work and the first corrects it. A failed step can be resumed without repeating the finished ones, and `mandor operation status` shows what the review found.
- An operation can wait for your approval, before it starts or at a gate between two steps. `mandor approval list`, `approve`, and `reject` decide.
- A label on a GitHub issue can start a workflow that has a `trigger`. `mandor server run` receives the webhooks, and `mandor event list` shows what came of each label, including why nothing did.
- Agents can run as a system user of their own, set with `run_as` under `runner`. Then they can neither open the database nor use your git credentials. A guide describes how to run all of mandor on a server with systemd.
- Agents can ask mandor by themselves, with a token that `mandor agent register` prints: over MCP with five tools, or over HTTP. They see the projects they have a role in, and the state, prompt, and result of the operations there. They cannot change any of it.
- mandor can make the labels of your repositories and keep them as you describe them under `resources` in `mandor.yaml`. `mandor resource plan` shows what would change, `apply` changes it after you confirm, `sync` finds what somebody changed on GitHub, and `mandor audit show` explains every change. mandor never deletes a label, and overwrites one that somebody else made only with `--adopt`.
- mandor acts on GitHub as a GitHub App of your own, or with a token. `plugins.settings.github` names the credential, and `mandor doctor` shows who mandor is there.
- A prompt can name a label by its key, such as `resources.github.labels.ready_dev.name`. No operation starts with a label that does not exist.
- `mandor operation publish` commits the work of an operation and pushes it to `origin` as a branch of its own.
- A repository in `mandor.yaml` can have a `setup` command that prepares each new worktree.
- mandor can be installed without keeping a clone, because the database migrations are part of the package.
- A package can add a workflow engine, an event source, or a resource provider as a plugin, with settings of its own under `plugins.settings`. `mandor plugin list` shows the active ones.
- `mandor doctor` also checks that a worker runs, that the command of each agent is installed, that every agent with a role is registered, and that a label can start each workflow with a trigger.
