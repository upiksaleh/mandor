# mandor

mandor is an event-driven control plane for coordinating AI agents. It keeps the decisions, policies, state, and audit trail for the work agents do on your repositories, while runners execute the agents themselves.

It is at an early stage: today it keeps track of projects, agents, and their roles, and runs a workflow as an operation: one agent, in a git worktree of its own, with a fixed prompt and an audit trail.

To try it, follow [Install mandor](docs/operations/install.md), then [Run an agent](docs/operations/first-run.md).

Licensed under the [Apache License 2.0](LICENSE).
