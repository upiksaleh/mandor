# Architecture

mandor is one Python package with one SQLite database. The CLI, the worker, and the server are separate processes that use the same services.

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
| `server` | answering agents, over HTTP and MCP, and receiving events | `app`, `core`, `sdk` |

`app.py` puts everything together. It finds plugins only through `registry.py`, so the ones that come with mandor get no special treatment.

A test enforces the table. It keeps two promises:

- **mandor decides, plugins report.** A plugin never sees the database, a policy, or another plugin, so it cannot approve or publish by itself.
- **Rules can be read and tested alone.** `core` knows nothing about SQL, the command line, or a vendor. In each feature, `model.py` holds the data and its rules, and `service.py` what can be done with it.

## The life of an operation

1. `mandor workflow run`, an event, or a remote MCP request calls `OperationStart`. It finds the project, repository, and agent, renders the prompt, and stores all of it as a snapshot. Later edits of the files do not matter.
2. The operation is `queued`, or `awaiting_approval` until somebody decides.
3. The worker claims it with a lease and asks the runner for a git worktree. Operations for the same work item share one, so they run one after the other, and it is only removed once the work item is closed and nothing in it would be lost. When agents run as a system user of their own, the worktree belongs to a repository of that user, and mandor only reaches it through commands it runs as that user.
4. The workflow engine works in that worktree. It ends, fails, or returns a gate, which makes the operation wait for approval again.
5. The worker stores the outcome. A worker that dies leaves its lease behind, and the next one cleans up.
6. `mandor operation publish`, or a step of the workflow, hands the worktree to a publisher, which commits and pushes it as a branch.

Every step writes an audit record in the transaction that changes the state. `mandor audit show` prints them, starting with the event that asked for the operation if there was one.

## The life of a turn

1. A step of a workflow runs `mandor agent run`. `TurnService` finds the operation, its worktree, and the profile, and renders the prompt.
2. In one transaction it chooses a session and stores the turn. A session belongs to a profile in a worktree. It is used again while it is young enough, the profile is still the same, and no other turn is using it.
3. The agent client, which is a plugin, builds the command. The agent runs in a process group of its own, so the worker can end it even when nobody else is left.
4. While the agent works, the client looks for the name of its session in every line, and mandor stores it at once. A step that runs out of time is killed, and could not store anything any more.
5. The client finds the answer. mandor checks its form and asks once more if it is wrong. An agent that no longer knows its session gets the whole question again in a new one.

## The life of a request of an agent

1. `TokenGate` checks the agent token on local MCP and HTTP requests. Signed webhooks have their own checks. When enabled, `RemoteRoutes` sends only the declared remote MCP and OAuth routes to FastMCP. `AgentService` maps the verified GitHub account ID to a registered agent. Both MCP endpoints use a `Caller` that names the agent.
2. `AgentRequests` is the same for HTTP and MCP. It calls a service and turns what comes back into an answer.
3. The service decides what this agent may see, by its role in the project. When an operator asks, the caller names no agent, and nothing is hidden.
4. For remote starts, `OperationStart` checks that the requesting agent may ask for this workflow in the project, even on retries. It scopes the idempotency key to the account and agent and selects the executing agent by workflow role. An operator must approve each new operation before the worker can take it.

## The life of a resource

1. Every command that opens the database first makes the stored resources match the declared ones, in the same transaction as the projects. This asks no vendor. The provider, which is a plugin, checks each `spec`.
2. `ResourceService.plan` looks at each resource and lets the provider compare. mandor decides what may be done about a difference: create, update, or leave alone what somebody else made.
3. `ResourceService.apply` gets the plan the operator saw. For each change it stores a run, looks once more, and only sends the change when nothing is different by then. The ID of the run is the operation ID in the audit log.
4. The answer of the vendor becomes the new state. When mandor ends before it knows the answer, the resource stays `planned`, and the next look finds out what became of it.
5. A prompt gets the name of a resource from the database when an operation starts, so it can only name one that mandor has seen.

## The life of an action on GitHub

1. `mandor github` creates a `Place`. In a workflow, the variable `MANDOR_OPERATION` names the operation, which knows the repository. Otherwise the operator names it.
2. `ActionService` makes a key of the operation, the kind of action, and its content. When it was stored as done before, that is the answer already.
3. The code host, which is a plugin, signs in as the identity the settings or the command chose, and tells whom GitHub will show. Only now the action is stored as started.
4. The code host sends it, with the key hidden in the text. After a broken connection, or when an earlier attempt never ended, mandor looks for the key first. A pull request is found by its branch.
5. The address is stored and printed. The texts themselves are never stored.

## The life of an event

1. The server hands a request to an event source, which is a plugin. The source checks that the request is genuine and translates it. Or the server asks the source every 30 seconds what is new. How far it has read is stored in the same transaction as the events, so nothing is lost or counted twice.
2. `EventService` finds the project that uses the repository and stores the event together with its work item. Only then does the server answer.
3. The worker takes the oldest waiting event, also while an agent works. For each workflow whose trigger fits it calls `OperationStart`, with an idempotency key made of the event and the workflow. So a worker that dies in between starts nothing twice. When the workflow has run too often for the same work item, `ActionService` says so there, once.
4. What came of it is stored with the event. `mandor event list` prints it.
