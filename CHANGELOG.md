# Changelog

## Unreleased

The first version. The [quick start](docs/operations/quick-start.md) shows how to use it.

### Added

- `mandor init` writes a configuration, `mandor.yaml`, and examples of workflows, prompts, and agent profiles in `.mandor/`. `mandor config validate` checks them, and `mandor doctor` checks the whole installation and says how to correct what is wrong.
- `mandor.yaml` names your projects, their repositories, and the role each agent has there. `mandor project` and `mandor agent` show and manage them.
- `mandor workflow run` gives a task to an agent and stores it as an operation, with a snapshot of its prompt. `mandor worker run` runs the operations one at a time, each in a git worktree of its own. A repository can have a `setup` command that prepares each new worktree.
- `mandor operation status` shows where the work is, which files changed, and what the agents answered last. `mandor operation cancel` stops an operation, and `mandor operation resume` continues a failed one in the same worktree.
- `mandor operation publish` commits the work and pushes it to `origin` as a branch, under a name you can choose.
- A workflow can have several steps and agents. They run on Spec Kit 1.4.5 or newer. In the example `feature`, a second agent reviews the work and the first corrects it. Resuming does not repeat finished steps.
- The example `issue-to-pr` turns an issue on GitHub into a pull request: an agent plans, you approve the plan, agents write and review, and the pull request closes the issue.
- `mandor github issue`, `comment`, and `pr` act on GitHub, and `mandor github review` reads what a review asks for. In a workflow each of them happens once, also when a step is repeated or a connection breaks.
- An operation can wait for your approval, before it starts or between two steps. `mandor approval list`, `approve`, and `reject` decide.
- A label on a GitHub issue can start a workflow. `mandor server run` receives the webhooks, and `mandor event list` shows what came of each label, including why nothing did.
- mandor can make the labels of your repositories and keep them as you describe them. `mandor resource plan` shows what would change, `apply` changes it after you confirm, and `sync` finds what somebody changed on GitHub. mandor never deletes a label, and overwrites one that somebody else made only with `--adopt`. A prompt can name a label by its key, so that no agent works with one that does not exist.
- You choose who GitHub shows for each kind of action: a GitHub App of your own, you, or you through the App after `mandor github login`. `mandor doctor` shows the names.
- Agents can ask mandor by themselves, over MCP or HTTP, with a token that `mandor agent register` prints. They see the projects they have a role in, and the state, prompt, and result of the operations there. They cannot change any of it.
- Agents can run as a system user of their own. Then they can neither open the database nor use your git credentials.
- `mandor audit show` tells the story of an operation or of a change on GitHub: who asked for each step, which agent it was for, who did it on GitHub, and why it was allowed.
- A package can add a workflow engine, an event source, a resource provider, or a code host as a plugin. `mandor plugin list` shows the active ones.
