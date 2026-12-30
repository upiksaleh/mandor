# mandor

mandor is an event-driven control plane for coordinating AI agents. It keeps the decisions, policies, state, and audit trail for the work agents do on your repositories, while runners execute the agents themselves.

It is at an early stage: today it keeps track of projects, agents, and their roles, and runs a workflow as an operation: one agent or several in steps, in a git worktree of its own, with a fixed prompt, approvals where you want them, and an audit trail. A label on a GitHub issue can start one. The result becomes a branch when you publish it. Agents can ask mandor about all of it over MCP. mandor also keeps the labels of your repositories as you describe them, under the name of a bot of your own.

To try it, follow [Install mandor](docs/operations/install.md), then [Run an agent](docs/operations/first-run.md), [Let several agents work on a task](docs/operations/multi-step-workflows.md), [Start work with a label on GitHub](docs/operations/github-labels.md), [Keep labels on GitHub as you describe them](docs/operations/manage-labels.md), and [Let an agent ask mandor](docs/operations/connect-an-agent.md). For daily use, [run it on a server](docs/operations/run-on-a-server.md).

To change mandor, start with [Contributing](CONTRIBUTING.md). To extend it without changing it, [write a plugin](docs/plugin-api/write-a-plugin.md).

Licensed under the [Apache License 2.0](LICENSE).
