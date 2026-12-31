# mandor

mandor is an event-driven control plane for coordinating AI agents. It keeps the decisions, policies, state, and audit trail for the work agents do on your repositories, while runners execute the agents themselves.

You write down a task, or add a label to an issue on GitHub. mandor lets Claude Code, Codex, or another agent with a command of its own work on it in a separate git worktree: one agent, or several in steps. It waits wherever you want to approve something first. The result becomes a branch in your repository, or a pull request that a bot of your own opens. When you ask for changes there, the same agents make them.

mandor is at an early stage. It runs on one computer, does one piece of work at a time, and you control it with the `mandor` command. It has no website yet.

**To try it, follow the [quick start](docs/operations/quick-start.md)**, from nothing to a first branch. After that:

| To | Read |
| --- | --- |
| know what an agent may do on your computer, and stop or continue it | [Run an agent](docs/operations/first-run.md) |
| have one agent write and another review, or approve a plan first | [Let several agents work on a task](docs/operations/multi-step-workflows.md) |
| get from an issue to a reviewed pull request, as a bot or as you | [Turn an issue into a pull request](docs/operations/issue-to-pull-request.md) |
| write your own workflows and prompts | [Describe workflows, prompts, and agents](docs/operations/operations.md) |
| approve plans, ask for reviews and follow CI fixes in GitHub | [Work from GitHub](docs/operations/work-from-github.md) |
| start work from GitHub | [Start work with a label on GitHub](docs/operations/github-labels.md) |
| have the same labels in every repository | [Keep labels on GitHub as you describe them](docs/operations/manage-labels.md) |
| ask Claude Code or Codex what became of the work | [Let an agent ask mandor](docs/operations/connect-an-agent.md) |
| keep mandor running, with agents that cannot use your credentials | [Run mandor on a server](docs/operations/run-on-a-server.md) |

To change mandor, start with [Contributing](CONTRIBUTING.md). To extend it without changing it, [write a plugin](docs/plugin-api/write-a-plugin.md).

Licensed under the [Apache License 2.0](LICENSE).
