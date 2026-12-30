# Describe workflows, prompts, and agents

A workflow gives one prompt to one agent, or to [several agents in steps](multi-step-workflows.md). Starting it creates an operation, which is one piece of work in one repository; see [Run an agent](first-run.md). `mandor workflow list` shows the workflows you have, and `mandor workflow inspect <workflow>` the inputs one takes.

The prompt, the inputs, and the command of the agent are stored when the operation starts. Editing the files later does not change it.

## Files in `.mandor/`

The folder is next to `mandor.yaml`. The file name, in lowercase letters, digits, and hyphens, is the name of the workflow, prompt, or agent. Run `mandor config validate` after each change. `version` is the version of the file format, so it stays `1`.

### `workflow-rules/<workflow>.yaml`

| Key | Meaning |
| --- | --- |
| `version` | `1` |
| `engine` | `builtin` for one agent, `speckit` for several steps. Default: `workflow_engine` under `defaults` in `mandor.yaml` |
| `workflow` | Only for `speckit`: folder of the workflow in `.specify/workflows/` |
| `prompt` | Name of the prompt |
| `role` | Role the agent must have in the project |
| `approval` | `none`, or `before_run` to [wait for your approval](multi-step-workflows.md#wait-for-your-approval) |
| `trigger` | Optional: what starts the workflow by itself, see below |

#### Triggers

A trigger starts the workflow [when a label is added to a GitHub issue](github-labels.md).

| Key | Meaning |
| --- | --- |
| `event` | `github.issues.labeled`, the only one so far |
| `label` | The label. Upper and lower case are the same |
| `input` | A template for each input of the prompt; the required ones have to be there. It can use `work_item.title`, `work_item.body`, `work_item.url`, `work_item.external_ref` (such as `owner/app#12`), and `work_item.labels` |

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

The agent also gets `HOME`, `PATH`, `USER`, `LOGNAME`, `SHELL`, `LANG`, `LC_ALL`, `TMPDIR`, and `TERM`, and nothing else from the environment of the worker. An agent [with a user of its own](run-on-a-server.md) gets no `TMPDIR`; its `HOME`, `USER`, `LOGNAME`, and `SHELL` are always those of that user, and its `PATH` starts with the `~/.local/bin` there.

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
