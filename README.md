# mandor

mandor is an event-driven control plane for coordinating AI agents. It keeps the decisions, policies, state, and audit trail for the work agents do on your repositories, while runners execute the agents themselves.

It is at an early stage: today it keeps track of projects, agents, and their roles, and runs a workflow as an operation: one agent or several in steps, in a git worktree of its own, with a fixed prompt, approvals where you want them, and an audit trail. The result becomes a branch when you publish it.

To try it, follow [Install mandor](docs/operations/install.md), then [Run an agent](docs/operations/first-run.md) and [Let several agents work on a task](docs/operations/multi-step-workflows.md).

To change mandor, start with [Contributing](CONTRIBUTING.md). To add a workflow engine without changing it, [write a plugin](docs/plugin-api/write-a-plugin.md).

Licensed under the [Apache License 2.0](LICENSE).
