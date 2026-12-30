# Run an agent

At the end of this guide an agent has worked on a task in a folder of its own, and you know where to find the result.

You need an [installed mandor](install.md), a project in `mandor.yaml`, and the command of your agent, such as `claude` or `codex`, installed and signed in.

## Before you start

- **The agent runs as you.** It has the rights of the user who runs the worker. Its sandbox is what keeps it in its folder, so do not remove the sandbox options from its profile. On a server, [give agents a user of their own](run-on-a-server.md).
- **Keep `mandor.yaml` out of other repositories.** The agents work in folders below it, and Claude Code also reads the instructions kept in every parent folder.

## Steps

1. Look at the profile of your agent in `.mandor/agent-profiles/`. `mandor init` wrote one for Claude Code and one for Codex:

   ```yaml
   command:
     - claude
     - -p
     - --permission-mode
     - acceptEdits
     - --settings
     - >-
       {"sandbox": {"enabled": true, "autoAllowBashIfSandboxed": true,
       "allowUnsandboxedCommands": false, "failIfUnavailable": true}}
   ```

   ```yaml
   command: [codex, exec, --sandbox, workspace-write]
   ```

   Without a sandbox, `claude -p` refuses shell commands that need a permission, so the agent cannot run tests. `codex exec` without `--sandbox` can only read.

   On Linux, the sandbox of Claude Code needs `bubblewrap` and `socat`. On Debian or Ubuntu, run `sudo apt-get install bubblewrap socat`. When either is missing, the operation fails and its last output says so.

   Ubuntu 26.04 also blocks this sandbox with an AppArmor profile of its own, `bwrap-userns-restrict`. The agent can then edit files but run no command, so no tests either, and the operation still ends as `succeeded`. `mandor operation status` shows it when the agent quotes the error:

   ```text
   apply-seccomp: write /proc/self/setgroups (nested userns is capability-restricted; caller must provide CAP_SYS_ADMIN): Permission denied
   ```

   Check it before you start. This prints nothing when the sandbox can work, and `Operation not permitted` when it is blocked:

   ```sh
   bwrap --ro-bind / / --unshare-user --unshare-pid --proc /proc unshare -Ur true
   ```

   [Troubleshoot sandboxing](https://code.claude.com/docs/en/sandbox-troubleshooting) describes what you can do about it. The sandbox of Codex is not affected.

2. Register the agent under the name it has in `mandor.yaml`:

   ```console
   $ mandor agent register claude --client claude-code
   registered claude
   its token, which mandor cannot show again:
   mandor_...
   ```

   You need the token only to [let the agent ask mandor](connect-an-agent.md) later, and can replace it then.

3. Start the worker in a second terminal and leave it running. It runs one operation at a time and logs to standard error:

   ```sh
   mandor worker run
   ```

4. Write the task in a file and start the workflow. The command prints the ID of the operation:

   ```console
   $ mandor workflow run implement --project example --input-file task=task.md
   op_zt5gk5g35aey
   ```

   Name the repository with `--repository` when the project has several, and the agent with `--agent` when several have the role. Without `--project`, mandor uses the default project of the agent named with `--agent`; choose it with `mandor project set-default <agent> <project>`.

## Check the result

```console
$ mandor operation status op_zt5gk5g35aey
op_zt5gk5g35aey
  state: succeeded
  project: example
  repository: app
  agent: claude
  workflow: implement
  started: 2026-12-29T11:40:34+00:00 by ada
  worktree: /srv/mandor/var/worktrees/op_zt5gk5g35aey
  branch: mandor/op_zt5gk5g35aey
  commits: 0
  uncommitted files: 1
    ?? hello.txt
  log: /srv/mandor/var/logs/op_zt5gk5g35aey.log
  next: the agent finished without an error; check its work, then run `mandor operation publish op_zt5gk5g35aey`

last output:
  [mandor] agent: claude
  I added hello.txt. No tests exist yet.
```

`succeeded` only means that the agent ended without an error. Read the changes in the worktree before you use them. mandor never commits for the agent, and an agent in a sandbox may be unable to commit, reach the network, or run every test.

The worktree starts from the newest default branch of `origin`, or from the local one when the clone has no `origin`. Your clone keeps its branch and files. Worktrees are never deleted; remove one you no longer need with `git worktree remove`.

`mandor operation list` shows the 20 newest operations, and `mandor audit show <operation>` everything that happened to one.

To push the work to `origin` as the branch `mandor/<operation>`, run `mandor operation publish <operation> --message <commit message>`; see [Publish the result](multi-step-workflows.md#publish-the-result).

## Stop or continue

- `mandor operation cancel <operation>` ends an operation for good. A running agent is told to stop within 15 seconds and killed 10 seconds later.
- `mandor operation resume <operation>` queues a failed operation again, with the same prompt and in the same worktree. The agent finds what it left there. The `command` and `env` of its profile are still those from the start of the operation, so after a change to the profile, start a new operation.
- Ctrl-C stops the worker together with its agent. The operation fails and can be resumed. The same happens to an operation whose worker was killed, as soon as the next worker starts.

## Prepare the worktree

A new worktree only holds the files git tracks. To install dependencies, give the repository a `setup` command in `mandor.yaml`:

```yaml
repositories:
  app:
    # ...
    setup: [uv, sync]
```

It runs once before the agent, in the worktree but outside the sandbox of the agent, and may take 10 minutes. When it fails, the agent does not start, and resuming the operation runs it again.

Next, [let several agents work on a task](multi-step-workflows.md).
