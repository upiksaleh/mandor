# Changelog

## Unreleased

The first version. The [quick start](docs/operations/quick-start.md) shows how to use it.

### Upgrade notes

- Run `mandor db migrate` to store workflow permissions and parent operation IDs. Revision `0025` adds `mcp_workflows` to project memberships. Existing agents start with an empty list. Remote access stays off until you configure it.

- `mandor up` runs the server and worker together. `mandor service install` installs a user
  systemd service, and `mandor status` summarizes operations without contacting the server.
- `mandor db migrate` keeps the three newest SQLite backups. `mandor db backup <file>` makes an
  explicit backup, and completed operation logs are removed after `storage.keep_logs`.

- Runner plugins need `merge_tree`. GitHub queues use the new `CodeHost` methods `open_pulls`, `pull_facts`, `update_branch`, and `merge`.
- Run `mandor db migrate` before starting this version. Existing projects have comment commands and status comments turned off. See [Work from GitHub](docs/operations/work-from-github.md) to enable them and update your workflow examples.
- Plugins that implement `CodeHost` need to accept repository references in `check` and support `status_comment`, `NewReview` and `ReviewRequest`.

### Fixed

- Child workflows now post status and approval requests on their own GitHub issues when the parent has status comments enabled. Restarting the worker also delivers missing requests for pending child approvals.

### Added

- [Connect a remote agent](docs/operations/connect-an-agent.md#connect-a-remote-agent) at `/remote/mcp` with GitHub OAuth. A mapped account can check project context and operation status and request workflows allowed by `mcp_workflows`. Every new request waits for operator approval. Local MCP and HTTP clients keep their existing tools and tokens.

- [Triage, split issues and propose prompt improvements](docs/operations/let-ai-decide.md)
  with the new example workflows. Risk labels in merge conditions require paths.

- Workflows can respond to newly opened GitHub issues and start child workflows from their
  `may_start` list. See the parent and children with `mandor operation status`.

- Retryable worker failures resume automatically after one, five, and fifteen minutes. Agent
  profiles can set `on_limit: wait` to wait for a vendor quota reset without holding a worker slot.

- [Merge queues](docs/operations/merge-queue.md) update pull requests, check the combined changes, and merge them one at a time per repository. Operators can manage them with `mandor merge` and `/mandor merge`. The `resolve-conflict` workflow helps repair a blocked branch.
- `worker.parallel` and `worker.per_agent` let independent operations run together while each work item keeps its own turn.
- Operators can approve, revise, reject, start, stop and retry work in GitHub comments. The bot can keep one status comment up to date for each operation.
- `mandor review` combines several reviewers. The `review-pr` workflow can submit the result through a separate GitHub App. Use `mandor github request-review` or `pr --reviewers` to ask people too.
- With GitHub polling, `fix-ci` can fix failing checks and publish a reviewed change on the pull request branch.
- `mandor init` writes a configuration, `mandor.yaml`, and examples of workflows, prompts, and agent profiles in `.mandor/`. `mandor config validate` checks them, and `mandor doctor` checks the whole installation and says how to correct what is wrong.
- `mandor.yaml` names your projects, their repositories, and the role each agent has there. `mandor project` and `mandor agent` show and manage them.
- `mandor workflow run` gives a task to an agent and stores it as an operation, with a snapshot of its prompt. `mandor worker run` runs one operation at a time by default, each in a git worktree. A repository can have a `setup` command that prepares each new worktree.
- `mandor operation status` shows where the work is, which files changed, and what the agents answered last. `mandor operation cancel` stops an operation, and `mandor operation resume` continues a failed one in the same worktree.
- `mandor operation publish` commits the work and pushes it to `origin` as a branch, under a name you can choose.
- A workflow can have several steps and agents. They run on Spec Kit 1.4.5 or newer. In the example `feature`, a second agent reviews the work and the first corrects it. Resuming does not repeat finished steps.
- The example `issue-to-pr` turns an issue on GitHub into a pull request: an agent plans, you approve the plan, agents write and review, and the pull request closes the issue.
- The example `revise-pr` makes the changes that a review with "Request changes" asks for, adds a commit to the pull request, and answers there. After five times for the same pull request it stops and says so; `max_runs` changes the number.
- `mandor agent run` lets a step of a workflow ask an agent. A profile of version 2 names the agent, Claude Code, Codex, or any other command, and the form of its answer, such as a verdict with findings. The agent goes on with its last session for the same issue or pull request, as long as that is cheap. `mandor operation status` shows the tokens of every turn.
- All operations for an issue and its pull request share one worktree and run one after the other. The worker removes it once the issue or the pull request is closed, but never what is only there. `mandor worktree list` and `remove` show and delete worktrees, and `runner.worktrees` chooses their folder and name.
- `mandor github issue`, `comment`, and `pr` act on GitHub, and `mandor github review` reads what a review asks for. In a workflow each of them happens once, also when a step is repeated or a connection breaks.
- An operation can wait for your approval, before it starts or between two steps. `mandor approval list`, `approve`, and `reject` decide.
- A label on a GitHub issue or a review of a pull request can start a workflow. `mandor server run` asks GitHub every 30 seconds with `events: poll`, or receives webhooks. `mandor event list` shows what came of each event, including why nothing did.
- When somebody without a say in the repository wrote what an agent would read, the operation waits for your approval first and says why.
- mandor can make the labels of your repositories and keep them as you describe them. `mandor resource plan` shows what would change, `apply` changes it after you confirm, and `sync` finds what somebody changed on GitHub. mandor never deletes a label, and overwrites one that somebody else made only with `--adopt`. A prompt can name a label by its key, so that no agent works with one that does not exist.
- You choose who GitHub shows for each kind of action: a GitHub App of your own, you, or you through the App after `mandor github login`. `mandor doctor` shows the names.
- Agents can ask mandor by themselves, over MCP or HTTP, with a token that `mandor agent register` prints. They see the projects they have a role in, and the state, prompt, and result of the operations there. They cannot change any of it.
- Agents can run as a system user of their own. Then they can neither open the database nor use your git credentials.
- `mandor audit show` tells the story of an operation or of a change on GitHub: who asked for each step, which agent it was for, who did it on GitHub, and why it was allowed.
- A package can add a workflow engine, an event source, a resource provider, a code host, or an agent client as a plugin. `mandor plugin list` shows the active ones.
