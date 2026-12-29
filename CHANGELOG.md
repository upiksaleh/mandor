# Changelog

## Unreleased

### Added

- `mandor init` writes a starting `mandor.yaml`, and `mandor config validate` checks it.
- `mandor db migrate` creates the SQLite database or brings it up to date.
- `mandor project list` and `mandor project show` display the projects, repositories, and agent roles declared in `mandor.yaml`.
- `mandor doctor` checks the configuration, database, git, and repository clones without changing anything.
