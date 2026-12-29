# Changelog

## Unreleased

### Upgrade notes

- Run `mandor db migrate` to add the tables for agents and operations.

### Added

- `mandor init` writes a starting `mandor.yaml`, and `mandor config validate` checks it.
- `mandor db migrate` creates the SQLite database or brings it up to date.
- `mandor project list` and `mandor project show` display the projects, repositories, and agent roles declared in `mandor.yaml`.
- `mandor doctor` checks the configuration, database, git, and repository clones without changing anything.
- `mandor agent register`, `list`, and `inspect` keep track of agents, and `mandor project set-default` chooses the project an agent works on when none is named.
- Workflows, prompts, and agent profiles are files in `.mandor/`. `mandor init` writes examples, `mandor config validate` and `mandor doctor` check them, and `mandor workflow list` and `inspect` show them.
- `mandor workflow run` and `mandor operation start` queue an operation with a snapshot of its prompt. `mandor operation list`, `mandor operation status`, and `mandor audit show` follow it.
