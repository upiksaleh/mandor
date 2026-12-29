# Describe workflows, prompts, and agents

A workflow gives one prompt to one agent. Starting it creates an operation, which is one piece of work in one repository; see [Run an agent](first-run.md). `mandor workflow list` shows the workflows you have, and `mandor workflow inspect <workflow>` the inputs one takes.

The prompt, the inputs, and the command of the agent are stored when the operation starts. Editing the files later does not change it.

## Files in `.mandor/`

The folder is next to `mandor.yaml`. The file name, in lowercase letters, digits, and hyphens, is the name of the workflow, prompt, or agent. Run `mandor config validate` after each change. `version` is the version of the file format, so it stays `1`.

### `workflow-rules/<workflow>.yaml`

| Key | Meaning |
| --- | --- |
| `version` | `1` |
| `engine` | `builtin`. Default: `workflow_engine` under `defaults` in `mandor.yaml` |
| `prompt` | Name of the prompt |
| `role` | Role the agent must have in the project |
| `approval` | `none` |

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

### `agent-profiles/<agent>.yaml`

| Key | Meaning |
| --- | --- |
| `version` | `1` |
| `command` | Program and arguments as a list, started without a shell. It receives the prompt on standard input |
| `env` | Names of additional environment variables to pass on, or `NAME=value`. Never a secret. `MANDOR_` variables are not passed on |
| `timeout_minutes` | How long the agent may run |
| `instructions` | Text placed before every prompt |

The agent also gets `HOME`, `PATH`, `USER`, `LOGNAME`, `SHELL`, `LANG`, `LC_ALL`, `TMPDIR`, and `TERM`, and nothing else from the environment of the worker.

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

`mandor agent inspect <agent>` shows it together with the role in each project. The manifest gives the agent no rights. Its default project is only used when `mandor.yaml` already gives the agent a role there.
