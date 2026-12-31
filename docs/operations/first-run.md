# Run an agent

At the end of this guide an agent has worked on a task in a folder of its own, and you know what it may do, how to stop or continue it, and how its work gets into your repository. The [quick start](quick-start.md) is the short version.

You need an [installed mandor](install.md), a project in `mandor.yaml`, and the command of your agent, such as `claude` or `codex`, installed and signed in.

## Before you start

- **The agent runs as you.** It has the rights of the user who runs the worker. Its sandbox lets it write only in its folder, so do not remove the sandbox options from its profile. It can still read most of your files, credentials included. On a server, [give agents a user of their own](run-on-a-server.md).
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

   Check it before you start. This prints nothing when the sandbox can work, and an error such as `Operation not permitted` when it is blocked:

   ```sh
   bwrap --ro-bind / / --unshare-user --unshare-pid --proc /proc unshare -Ur true
   ```

   [Troubleshoot sandboxing](https://code.claude.com/docs/en/sandbox-troubleshooting) describes what you can do about it. The sandbox of Codex is not affected. `mandor init` also wrote the profile `claude-on-host.yaml`, which starts Claude Code without a sandbox. Read what it says before you use it.

2. Register the agent under the name it has in `mandor.yaml`:

   ```console
   $ mandor agent register claude --client claude-code
   registered claude
   its token, which mandor cannot show again:
   mandor_...
   ```

   You need the token only to [let the agent ask mandor](connect-an-agent.md) later, and can replace it then.

3. Start the server and worker together and leave them running. Logs go to standard error, and one operation runs at a time by default. You can [set concurrency limits](merge-queue.md).

   ```sh
   mandor up
   ```

   `mandor status` shows what waits for you, what is running, the merge queue, and the next retry.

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

The worktree starts from the newest default branch of `origin`, or from the local one when the clone has no `origin`. Your clone keeps its branch and files.

`mandor worktree list` shows all worktrees, and what is only there. When you no longer need one, `mandor worktree remove <name>` deletes it. It refuses while something is only there, unless you add `--discard`. Worktrees for an issue or a pull request [go away by themselves](issue-to-pull-request.md#one-worktree-for-everything).

`mandor operation list` shows the 20 newest operations. `mandor audit show <operation>` tells the story of one: who asked for each step, which agent it was for, and why it was allowed.

## Publish the result

Read the changes in the worktree, then push them as a branch:

```console
$ mandor operation publish op_zt5gk5g35aey --message "feat: add the export"
published mandor/op_zt5gk5g35aey (commits: 1, newest: 4f1c2d9a7b30)
```

`--message` commits what is not committed yet, with your git identity. mandor pushes to `origin` with your credentials, only this branch, and never with force. Give the branch another name with `--branch`; the default branch is refused. Work on an issue or a pull request that has a branch already goes there. A bot can [commit and push instead of you](issue-to-pull-request.md#choose-who-mandor-is). The hooks of the repository run, outside any sandbox, so look at changes to files they use as well. When a hook refuses, its message is shown and nothing is pushed.

Only a succeeded operation can be published. Publishing again sends only what is new.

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

Next, [let several agents work on a task](multi-step-workflows.md), and then [turn an issue into a pull request](issue-to-pull-request.md).
