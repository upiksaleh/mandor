# Describe workflows, prompts, and agents

A workflow gives one prompt to one agent, or to [several agents in steps](multi-step-workflows.md). Starting it creates an operation, which is one piece of work in one repository; see [Run an agent](first-run.md). `mandor workflow list` shows the workflows you have, and `mandor workflow inspect <workflow>` the inputs one takes.

The prompt, the inputs, and the command of the agent are stored when the operation starts. Editing the files later does not change it.

## Files in `.mandor/`

The folder is next to `mandor.yaml`. The file name, in lowercase letters, digits, and hyphens, is the name of the workflow, prompt, or agent. Run `mandor config validate` after each change. `version` is the version of the file format, so do not count it up.

### `workflow-rules/<workflow>.yaml`

| Key | Meaning |
| --- | --- |
| `version` | `1` |
| `engine` | `builtin` for one agent, `speckit` for several steps. Default: `workflow_engine` under `defaults` in `mandor.yaml` |
| `workflow` | Only for `speckit`: folder of the workflow in `.specify/workflows/` |
| `prompt` | Name of the prompt |
| `role` | Role the agent must have in the project |
| `approval` | `before_run` to [wait for your approval](multi-step-workflows.md#wait-for-your-approval) every time, `untrusted` only when somebody without a say in the repository wrote what the agents would read, or `none`. Default: `untrusted` with a trigger, otherwise `none` |
| `max_runs` | How often events may start the workflow for the same issue or pull request. Default: `5` |
| `trigger` | Optional: what starts the workflow by itself, see below |

#### Triggers

A trigger starts the workflow [when something happens on GitHub](github-labels.md).

| Key | Meaning |
| --- | --- |
| `event` | `github.issues.labeled` for a label on an issue, or `github.pull_request.changes_requested` for a review with "Request changes" |
| `label` | The label, only for `github.issues.labeled`. Upper and lower case are the same |
| `input` | A template for each input of the prompt; the required ones have to be there |

The templates can use these variables:

- `work_item.title`, `work_item.body`, `work_item.url`, `work_item.external_ref` (such as `owner/app#12`), and `work_item.labels`, of the issue or the pull request
- `review.author`, `review.body`, and `review.comments`, only for a review. Each comment on a line starts with its place, such as `app.py:12:`

An owner, member, or collaborator of the repository has a say in it, and so does your own bot.

After the last of its `max_runs`, mandor comments once on the issue or pull request and starts nothing more there. Raise the number to go on. What you start yourself with `mandor workflow run` does not count.

### `prompts/<prompt>.md`

```markdown
---
version: 1
input:
  task: {type: string, required: true}
---
Work on this task in {{ repository.name }}:

{{ input.task }}
```

The text is a [Jinja](https://jinja.palletsprojects.com/) template. An input has the type `string`, `number`, or `boolean`. For an optional input, write `{{ input.note | default('') }}`. The value of an input is inserted as it is and never treated as a template.

These variables exist besides `input`:

- `project.name`
- `repository.name`, `repository.provider`, `repository.external_ref`, `repository.role`, `repository.default_branch`
- `agent.name`, `agent.role`
- `operation.id`, `operation.workflow`
- `resources`, see below

#### Resources in a prompt

A prompt can use the [labels you describe](manage-labels.md) instead of writing their names by hand:

```markdown
When you are done, add the label {{ resources.github.labels.ready_dev.name }}.
Use no other labels than these: {{ resources.available.github.labels | join(', ') }}.
```

| Variable | Meaning |
| --- | --- |
| `resources.github.labels.<key>.name` | The name of the label. The key is the name in lowercase, with `_` for everything but letters and digits: `ready_dev` for `ready-dev` |
| `resources.github.labels.<key>.external_ref` | The number GitHub gave the label |
| `resources.available.github.labels` | A list with the names of all labels that can be used in the repository of the operation |

- `mandor config validate` finds a key that you do not describe in any project.
- An operation does not start with a label that belongs to another repository (`PROMPT_CONTEXT_INCOMPLETE`), or that mandor has never seen on GitHub (`RESOURCE_NOT_READY`). For the second, run `mandor resource apply`.
- A label that somebody changed since can still be used.
- Two labels of a project cannot have the same key, such as `ready-dev` and `ready_dev`.

### `agent-profiles/<agent>.yaml`

| Key | Meaning |
| --- | --- |
| `version` | `1` |
| `command` | Program and arguments as a list, started without a shell. It receives the prompt on standard input |
| `env` | Names of additional environment variables to pass on, or `NAME=value`. Never a secret. Names that start with `MANDOR_` are refused |
| `timeout_minutes` | How long the agent may run |
| `instructions` | Text placed before every prompt |

The examples of `mandor init` are `claude` and `codex`, both with a sandbox, and `claude-on-host` without one.

Every agent also gets `HOME`, `PATH`, `USER`, `LOGNAME`, `SHELL`, `LANG`, `LC_ALL`, `TMPDIR`, and `TERM`, and nothing else from the environment of the worker. An agent [with a user of its own](run-on-a-server.md) gets no `TMPDIR`; its `HOME`, `USER`, `LOGNAME`, and `SHELL` are always those of that user, and its `PATH` starts with the `~/.local/bin` there.

#### Agents that a step asks

A profile of version 2 is for [`mandor agent run`](multi-step-workflows.md#ask-an-agent-in-a-step). You name the agent, and mandor puts its command together. The examples are `developer` and `reviewer`.

| Key | Meaning |
| --- | --- |
| `version` | `2` |
| `client` | `claude-code`, `codex`, or `command` for any other program |
| `model`, `effort` | Optional: which model, and how hard it thinks. Not for `command` |
| `args` | Optional: a list with more options for the program. Not for `command` |
| `command` | Only for `command`: program and arguments as a list. The program reads the prompt from standard input and prints its answer |
| `output` | The form of the answer: `text`, `review`, or the name of [a schema of your own](#schemasschemajson). Default: `text` |
| `session` | Optional: when the agent goes on where it was, see below. Not for `command`. Without it, every turn starts anew |
| `timeout_minutes`, `instructions` | As above |
| `env` | As above. The profile of the agent with the role has to pass a variable on as well, because the steps get no others |

`output: review` asks for a `verdict`, which is `approve` or `request_changes`, a `summary`, and `findings`, each with `file`, `line`, `severity`, and `text`.

**Sessions.** An agent that goes on with its session still knows what it did and why, and reads most of it from its cache, which costs much less.

```yaml
session: {reuse_within: 55m, when_expired: new}
```

- `reuse_within` is the time since the last turn, in minutes (`m`), hours (`h`), or days (`d`). With `when_expired: resume` the agent goes on after that as well, and pays the full price once.
- Claude Code keeps its cache for one hour when you have a subscription, and for [5 minutes with an API key](https://code.claude.com/docs/en/prompt-caching).
- Every profile has a session of its own for each issue or pull request, which all operations for it share.
- A new session also starts when you change anything in the profile but its time limit and `session`, and when the agent no longer has the old one. `mandor operation status` shows for each turn whether it was new or continued.

### `schemas/<schema>.json`

The form of an answer, as a [JSON Schema](https://json-schema.org/) for an object. mandor knows the keywords `type`, `enum`, `properties`, `required`, `additionalProperties`, `items`, `title`, and `description`, and refuses a file with others.

## Describe an agent in more detail

`mandor agent register <agent> --manifest <file>` reads a JSON file instead of `--client`. Only the first two keys are required:

```json
{
  "protocol_version": 1,
  "client": "claude-code",
  "models": ["opus"],
  "reasoning_efforts": ["medium", "high"],
  "cloud": false,
  "runners": ["local"],
  "environment": {"os": "darwin"},
  "default_project": "example"
}
```

An agent that is [connected to mandor](connect-an-agent.md) sends it by itself. `mandor agent inspect <agent>` shows it together with the role in each project. The manifest gives the agent no rights. Its default project is only used when `mandor.yaml` already gives the agent a role there.
