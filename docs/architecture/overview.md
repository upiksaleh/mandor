# Architecture

mandor is one Python package with one SQLite database. The CLI and the worker are separate processes that use the same services.

## Packages

| Package | What it holds | May import |
| --- | --- | --- |
| `sdk` | what plugins may rely on: contracts, the values they exchange, errors | nothing of mandor |
| `core` | what mandor decides, one folder per feature | `sdk` |
| `worker` | taking queued operations and running them | `core`, `sdk` |
| `storage` | the SQLite tables, queries, and migrations | `core`, `sdk` |
| `config` | reading `mandor.yaml` and `.mandor/` | `core`, `sdk` |
| `plugins` | the plugins that come with mandor | `sdk` |
| `cli` | the commands | `app`, `core`, `sdk` |

`app.py` puts everything together. It finds plugins only through `registry.py`, so the ones that come with mandor get no special treatment.

A test enforces the table. It keeps two promises:

- **mandor decides, plugins report.** A plugin never sees the database, a policy, or another plugin, so it cannot approve or publish by itself.
- **Rules can be read and tested alone.** `core` knows nothing about SQL, the command line, or a vendor. In each feature, `model.py` holds the data and its rules, and `service.py` what can be done with it.

## The life of an operation

1. `mandor workflow run` calls `OperationStart`. It finds the project, repository, and agent, renders the prompt, and stores all of it as a snapshot. Later edits of the files do not matter.
2. The operation is `queued`, or `awaiting_approval` until somebody decides.
3. The worker claims it with a lease and asks the runner for a git worktree.
4. The workflow engine works in that worktree. It ends, fails, or returns a gate, which makes the operation wait for approval again.
5. The worker stores the outcome. A worker that dies leaves its lease behind, and the next one cleans up.
6. `mandor operation publish` hands the worktree to a publisher, which pushes it as a branch.

Every step writes an audit record in the transaction that changes the state. `mandor audit show` prints them.
