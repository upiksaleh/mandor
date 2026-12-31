# Let an agent ask mandor

At the end of this guide you can ask Claude Code or Codex what became of an operation, and the agent finds out by itself.

You need a mandor that can already [run an agent](first-run.md), and an agent on the same computer. For one on another computer, see [below](#from-another-computer).

## What an agent can do

With its token an agent can

- see the projects in which `mandor.yaml` gives it a role, and all operations in them, with their prompts and results
- change what mandor knows about the agent itself, such as its models

It cannot start, stop, approve, or publish anything. That takes the `mandor` command.

A token works for everybody who has it, so treat it like a password, and give each agent its own.

## Steps

1. Get a token. mandor prints one when you register an agent. An agent that is already registered gets a new one:

   ```console
   $ mandor agent register claude --new-token
   replaced the token of claude; the old one no longer works
   its token, which mandor cannot show again:
   mandor_...
   ```

2. Put it into a variable where the agent starts, for example in a file only you can read, which your shell loads:

   ```sh
   export MANDOR_AGENT_TOKEN=mandor_...
   ```

3. Start the server and leave it running. It needs a secret only when a workflow waits for GitHub and GitHub [sends webhooks](github-labels.md#let-github-send-webhooks):

   ```sh
   mandor server run
   ```

4. Tell the agent where mandor is. For Claude Code, keep the single quotes, so that it stores the name of the variable instead of the token:

   ```sh
   claude mcp add --transport http --scope user mandor http://127.0.0.1:8000/mcp \
     --header 'Authorization: Bearer ${MANDOR_AGENT_TOKEN}'
   ```

   For Codex:

   ```sh
   codex mcp add mandor --url http://127.0.0.1:8000/mcp --bearer-token-env-var MANDOR_AGENT_TOKEN
   ```

## Check the result

```console
$ claude mcp list
mandor: http://127.0.0.1:8000/mcp (HTTP) - ✔ Connected
```

Then ask the agent: "What became of the latest operation in mandor?" It describes itself to mandor first; `mandor agent inspect <agent>` shows what it said.

A script has to allow the tools: `claude -p --allowedTools 'mcp__mandor__*'`.

## When it does not work

| What you see | What to do |
| --- | --- |
| `AUTHENTICATION_REQUIRED`, or HTTP 401 | `MANDOR_AGENT_TOKEN` is not set where the agent starts, or the token was replaced |
| No connection | Start `mandor server run` |
| `PROJECT_CONTEXT_REQUIRED` | Name the project, or choose one with `mandor project set-default <agent> <project>` |
| `PROJECT_ACCESS_DENIED` | Give the agent a role in the project in `mandor.yaml`, then restart the server |

The server logs every request with its `correlation_id`, which each error names as well.

## Tools and addresses

Programs that do not speak MCP get the same answers over HTTP:

| Tool | HTTP | What it answers |
| --- | --- | --- |
| `mandor_bootstrap` | `POST /api/v1/bootstrap` | stores the [description of the agent](operations.md#describe-an-agent-in-more-detail), and returns its projects and roles |
| `mandor_project_context` | `GET /api/v1/project-context?project=<project>` | the role of the agent, and the repositories |
| `mandor_operation_status` | `GET /api/v1/operations`, `GET /api/v1/operations/<operation>` | the 20 newest operations, or one |
| `mandor_prompt_context` | `GET /api/v1/operations/<operation>/prompt` | the prompt the operation was started with |
| `mandor_operation_result` | `GET /api/v1/operations/<operation>/result` | worktree, branch, uncommitted files, the end of the output, the answers of steps, and the address of the pull request |

```console
$ curl -H "Authorization: Bearer $MANDOR_AGENT_TOKEN" http://127.0.0.1:8000/api/v1/project-context
{"code":"PROJECT_CONTEXT_REQUIRED","message":"name a project: claude has a role in example","details":{"projects":["example"]},"retryable":false,"correlation_id":"cor_f7bm6uty7ykg"}
```

A result shows at most the last 20,000 characters of the output, the first 20,000 of each step, and 100 files. A prompt is never cut.

## From another computer

The server only listens on its own computer, and the token would cross the network unprotected. Let SSH carry the requests, then use the same addresses as above:

```sh
ssh -N -L 8000:127.0.0.1:8000 <server>
```

## Good to know

- Agents that mandor starts do not get the token, because mandor passes no variable on that starts with `MANDOR_`. When their configuration names mandor, they report it as unavailable and work without it.
- Prompts, outputs, and issues can hold text from strangers. mandor tells the agent to treat it as information. An agent that may do much on your computer is still safer with the sandbox on.
