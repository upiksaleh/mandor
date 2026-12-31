# Let several agents work on a task

At the end of this guide one agent has written the code, another has reviewed it, the first has corrected it, and the result is a branch in your repository.

You need a mandor that can already [run an agent](first-run.md), and the `claude` and `codex` commands, installed and signed in.

Workflows with several steps run on [Spec Kit](https://github.com/github/spec-kit). mandor needs version 1.4.5 or newer:

```sh
uv tool install specify-cli
```

## Run the example

`mandor init` wrote the workflow `feature` with three steps: `implement`, `review`, and `fix`.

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

**Read it before you [publish the result](first-run.md#publish-the-result).** `succeeded` only means that every step ended without an error. A reviewer that could not read the changes ends that way too, and only its answer tells you.

After 40 lines the answer is cut. All of it is in `.specify/workflows/runs/` in the worktree, in the file `state.json` of the run.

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

A workflow with [a trigger](github-labels.md) asks before any agent starts as well, when somebody without a say in the repository wrote what the agents would read. The reason is shown with the approval. `approval: none` in its rule turns this off.

Agents run as you, unless you [give them a user of their own](run-on-a-server.md). Without one, only their sandbox keeps them from approving their own work, so keep the sandbox options.

## Continue after a failure

`mandor operation status` shows the step that failed, and the end of what it wrote to standard error. `mandor operation resume <operation>` continues at this step and does not repeat the finished ones. This also works after Ctrl-C and after the time limit.

When Spec Kit itself was killed, for example because the computer lost power, it cannot continue the run. mandor then starts a new run in the same worktree: the steps are repeated, gates are asked again, and the agents find the files that were there.

## Ask an agent in a step

A step of type `prompt` starts an agent anew and hands on whatever it writes. `mandor agent run`, in a step of type `shell`, does more:

- The answer can have a form that the workflow can act on, such as a verdict.
- The agent can go on where it was, instead of reading the repository again.
- `mandor operation status` shows how many tokens each turn took.

This step asks the profile `reviewer`, and the next one only runs when it does not approve:

```yaml
- id: review
  type: shell
  strict: true
  timeout: 3900
  output_format: json
  env: {TASK: "{{ inputs.mandor_prompt }}"}
  run: |
    mandor agent run reviewer <<END
    Review the uncommitted changes in this repository, which are for this task:

    $TASK
    END
- id: unless-approved
  type: if
  condition: "{{ steps.review.output.data.verdict != 'approve' }}"
  then:
    # ...
```

- The profile is a file in `.mandor/agent-profiles/` with `version: 2`. [It says](operations.md#agents-that-a-step-asks) which agent this is, what its answers look like, and when it goes on with its session. The examples are `developer` and `reviewer`.
- The prompt comes from standard input, or from a file in `.mandor/prompts/` with `--prompt <prompt> --input <name>=<value>`.
- The command prints nothing but the answer. What the agent writes besides that is in the log of the operation. An answer in the wrong form is asked for once more, and then the step fails, so a reviewer never approves by accident.
- Give the step a longer `timeout` than the profile has. Otherwise Spec Kit ends the step first, and you do not learn why.
- Set `strict: true` and pass texts on with `env`, as above. A text inside `run` could run commands of its own.
- The agents have to run as you. With [a user of their own](run-on-a-server.md), the steps have no access to mandor, so use `prompt` steps then.

The examples [`issue-to-pr` and `revise-pr`](issue-to-pull-request.md) ask all their agents like this.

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
- Give every step that starts an agent a `timeout` in seconds, or Spec Kit stops it after 300.
- Set `capture: true` on a `prompt` step whose answer a later step or you should read. `mandor operation status` shows it, and the log leaves it out. Of a step in a loop, only the newest answer is shown.
- A `shell` step runs outside any sandbox, as the same user as the agents. Do not let it run files an agent may have changed, unless a gate comes first.
- Use [`mandor github`](issue-to-pull-request.md#change-the-workflow) in a `shell` step to comment on an issue or to open a pull request. It knows its operation from the variables `MANDOR_CONFIG` and `MANDOR_OPERATION`, which every step gets.
- Steps of type `workflow`, which call another workflow, are not supported yet.

The workflow is stored when the operation starts, so later edits do not change it. mandor copies `.specify/` to the worktree and hides it from git there; files of that folder your repository tracks itself are left alone.

Next, [turn an issue into a pull request](issue-to-pull-request.md).
