# Let an agent ask mandor

At the end of this guide you can ask Claude Code or Codex what became of an operation, and the agent finds out by itself.

Start with a mandor that can already [run an agent](first-run.md). On the same computer, follow the token setup below. For another computer, use an [SSH tunnel](#from-another-computer) or [connect a remote agent](#connect-a-remote-agent) with GitHub OAuth.

## What an agent can do

With a local token an agent can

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

3. Start the server and leave it running. The local MCP endpoint needs no OAuth credentials. If GitHub [sends webhooks](github-labels.md#let-github-send-webhooks), supply the webhook secret too.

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

## Connect a remote agent

Use this option for a cloud client that supports Streamable HTTP and OAuth. You need a public HTTPS address and a reverse proxy in front of mandor. This example uses `https://mcp.example.org` and a project named `example`. The automated tests exercise the login flow with a stand-in for GitHub. Check the public connection with your own client before relying on it.

Remote access is off by default. A remote agent can check project context and operation status. You can also let it request selected workflows. Each new request waits for you to approve it in the CLI, even when the workflow has `approval: none`. Later gates still apply. The remote endpoint has no tools to read prompts or full results, change a registration, approve, resume, cancel or publish work.

### Set up the account

1. [Create a GitHub OAuth App](https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/creating-an-oauth-app) for login. Set its homepage to `https://mcp.example.org` and its authorization callback URL to `https://mcp.example.org/auth/callback`. The OAuth client asks for `read:user`. Keep the credentials for GitHub repository actions separate.
2. Give only the server the OAuth client secret via `MANDOR_OAUTH_SECRET` or a private `file://` reference. Keep the server user's FastMCP data directory private and persistent. FastMCP stores encrypted OAuth state there.
3. Run `mandor db migrate` before registering a dedicated requesting agent with `mandor agent register cloud --client remote`. Keep the local token it prints private. The cloud client signs in through GitHub. Find the numeric ID of the GitHub account you want to allow, for example with `gh api user --jq .id` while signed in as that user.
4. Merge these entries into the existing `server` and `projects` sections of `mandor.yaml`. Replace the origin, client ID and account ID. Keep your repositories and the agent with the `developer` role that runs `implement`.

   ```yaml
   server:
     remote_mcp:
       base_url: https://mcp.example.org
       client_id: your-oauth-client-id
       credential_ref: env://MANDOR_OAUTH_SECRET
       accounts:
         "123": cloud
   projects:
     example:
       agents:
         cloud:
           role: reader
           mcp_workflows: [implement]
   ```

   Omit `mcp_workflows` for read access alone. The role name `reader` is an example. The workflow list grants permission to request work in this project. The workflow's own role selects the executing agent.
5. Run `mandor config validate`, then restart mandor. If you run the two processes separately, restart both `mandor server run` and `mandor worker run`.

### Forward the public routes

Preserve the public `Host` header and pass the original paths to the server. Forward only these paths on the MCP host. Keep `/mcp`, `/api/v1` and every other path private. Avoid logging authorization headers, cookies or query strings on the proxy.

| Purpose | Paths |
| --- | --- |
| Remote MCP | `/remote/mcp` |
| Discovery | `/.well-known/oauth-protected-resource/remote/mcp`, `/.well-known/oauth-authorization-server` |
| Login and consent | `/register`, `/authorize`, `/consent`, `/auth/callback`, `/token` |

Check `https://mcp.example.org/.well-known/oauth-protected-resource/remote/mcp`. Its `resource` must be `https://mcp.example.org/remote/mcp`. A request to the MCP endpoint without a token should receive a `401` challenge with a link to that metadata. A `421` means the host differs from `base_url`. A `403` can mean an unexpected browser origin, an unmapped account or missing project access.

### Request and verify one job

Connect the client to `https://mcp.example.org/remote/mcp`, sign in with the mapped GitHub account and check `mandor_project_context` for `example`. `mandor_operation_status` shows operations in the agent's projects. Ask the client to call `mandor_operation_start` with these arguments.

```json
{
  "project": "example",
  "workflow": "implement",
  "inputs": {"task": "Add one usage example to the README"},
  "idempotency_key": "readme-example-1"
}
```

Use text for each input. If the project has several repositories, include `repository`. If you omit `project`, the requesting agent needs a default project. Reuse the same key and arguments after a lost response. Changing the request under the same key returns `IDEMPOTENCY_CONFLICT`. Use a new key for a new job.

The reply includes `operation_id`, `state` and `approval_id`. For a new request, expect `awaiting_approval`. Check `mandor approval list` in your terminal. Use `mandor approval approve <approval_id>` to inspect the prompt and confirm, or `mandor approval reject <approval_id>` to cancel. Ask the client for `mandor_operation_status` with the operation ID. `mandor audit show <operation_id>` identifies the requester and the executing agent.

### Revoke access

Remove an account from `accounts` to deny its next remote request. Use `accounts: {}` when removing the last account. To remove only the right to request work, set `mcp_workflows: []` and run `mandor project list` to load the updated memberships. Check pending requests separately with `mandor approval list`. To turn off the endpoint, remove `server.remote_mcp`, restart the server and remove the proxy routes. Local agents keep their tokens.

## Good to know

- Agents that mandor starts do not get the token, because mandor passes no variable on that starts with `MANDOR_`. When their configuration names mandor, they report it as unavailable and work without it.
- Prompts, outputs, and issues can hold text from strangers. mandor tells the agent to treat it as information. An agent that may do much on your computer is still safer with the sandbox on.
