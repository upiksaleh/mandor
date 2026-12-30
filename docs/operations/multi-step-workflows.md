# Let several agents work on a task

At the end of this guide one agent has written the code, another has reviewed it, the first has corrected it, and the result is a branch in your repository.

You need a mandor that can already [run an agent](first-run.md), and the `claude` and `codex` commands, installed and signed in.

Workflows with several steps run on [Spec Kit](https://github.com/github/spec-kit). mandor needs version 1.4.5 or newer:

```sh
uv tool install specify-cli
```

## Run the example

`mandor init` wrote the workflow `feature` with three steps: `implement`, `review`, and `fix`. If your `.mandor/` is older, run `mandor init` in an empty folder and copy `.mandor/workflow-rules/feature.yaml` and `.specify/` from there. Also copy the entry under `env` in `.mandor/agent-profiles/claude.yaml`: without it, the steps of Claude Code run without a sandbox and cannot run commands.

1. Look at the steps and check the files:

   ```sh
   mandor workflow inspect feature
   mandor config validate
   mandor doctor
   ```

2. Start it like any other workflow, with a worker running:

   ```sh
   mandor workflow run feature --project example --input-file task=task.md
   ```

3. Follow it. `step` is the one it is at:

   ```console
   $ mandor operation status op_zt5gk5g35aey
   op_zt5gk5g35aey
     state: running
     ...
     step: review
   ```

All steps work in the same worktree. When the review is done, `mandor operation status` also shows what it found:

```console
$ mandor operation status op_24xg6zhfguur
op_24xg6zhfguur
  state: succeeded
  ...

output of step review:
  - [median.py:4] Even-length inputs return the upper middle value instead of averaging the two middle values. `median([1, 2, 3, 4])` returns `3`, but should return `2.5`.
  - [median.py:4] Empty input raises `IndexError`, contradicting the documented `ValueError`.
  ...
```

**Read it before you publish.** `succeeded` only means that every step ended without an error. A reviewer that could not read the changes ends that way too, and only its answer tells you.

After 40 lines the answer is cut. All of it is in `.specify/workflows/runs/` in the worktree, in the file `state.json` of the run.

## Publish the result

Read the changes in the worktree, then push them as a branch:

```console
$ mandor operation publish op_zt5gk5g35aey --message "feat: add the export"
published mandor/op_zt5gk5g35aey (commits: 1, newest: 4f1c2d9a7b30)
```

`--message` commits what is not committed yet, with your git identity. mandor pushes to `origin` with your credentials, only this branch, and never with force. The hooks of the repository run, outside any sandbox, so look at changes to files they use as well. When a hook refuses, its message is shown and nothing is pushed.

Only a succeeded operation can be published. Publishing again sends only what is new.

## Wait for your approval

There are two places where an operation can wait for you.

**Before any agent starts.** Set `approval: before_run` in `.mandor/workflow-rules/<workflow>.yaml`. This works for every workflow.

**Between two steps.** Add a gate to `.specify/workflows/<workflow>/workflow.yml`, and an input that carries your decision:

```yaml
inputs:
  mandor_prompt: {type: string, required: true}
  plan_verdict: {type: string}
steps:
  # ...
  - id: check-plan
    type: gate
    message: "Follow this plan?"
    verdict_input: plan_verdict
```

Every gate needs an input of its own, without a default, and cannot be in a loop: Spec Kit remembers an answer, so the next gate that reads the same input would let the run through.

The operation then waits in state `awaiting_approval`:

```sh
mandor approval list
mandor approval approve <approval>
mandor approval reject <approval>
```

`approve` shows what you approve and asks for confirmation: before a start the whole prompt and what runs, at a gate its message, the worktree, and the changed files. `reject` cancels the operation for good. An approval nobody decides expires after 7 days, and the operation fails; `mandor operation resume <operation>` asks again.

Agents run as you, unless you [give them a user of their own](run-on-a-server.md). Without one, only their sandbox keeps them from approving their own work, so keep the sandbox options.

## Continue after a failure

`mandor operation resume <operation>` continues at the step that failed and does not repeat the finished ones. This also works after Ctrl-C and after the time limit.

When Spec Kit itself was killed, for example because the computer lost power, it cannot continue the run. mandor then starts a new run in the same worktree: the steps are repeated, gates are asked again, and the agents find the files that were there.

## Write your own workflow

A rule in `.mandor/workflow-rules/` names the workflow and the prompt:

```yaml
version: 1
engine: speckit
workflow: feature           # .specify/workflows/feature/workflow.yml
prompt: implement
role: developer
approval: none
```

- The rendered prompt arrives in the input `mandor_prompt`, which the workflow has to declare with type `string`. It is passed as an argument, which Linux limits to 128 KiB.
- The profile of the agent with the role gives the `instructions`, `env`, and `timeout_minutes`, which covers the whole run. Its `command` is not used: each step names its own agent with `integration`.
- Add options to the command of an agent with `SPECKIT_INTEGRATION_<AGENT>_EXTRA_ARGS` under `env`. Codex needs none for a review, because it can only read by default.
- Give every `prompt` step a `timeout` in seconds, or Spec Kit stops it after 300.
- Set `capture: true` on a `prompt` step whose answer a later step or you should read. `mandor operation status` shows it, and the log leaves it out. Of a step in a loop, only the newest answer is shown.
- A `shell` step runs outside any sandbox, as the same user as the agents. Do not let it run files an agent may have changed, unless a gate comes first.
- Steps of type `workflow`, which call another workflow, are not supported yet.

The workflow is stored when the operation starts, so later edits do not change it. mandor copies `.specify/` to the worktree and hides it from git there; files of that folder your repository tracks itself are left alone.
