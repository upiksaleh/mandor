# Start an operation

An operation is one piece of work for one agent in one repository. At the end of this guide one is queued. Running it needs a worker, which mandor does not have yet.

You need an [installed mandor](install.md) with a project in `mandor.yaml`.

## Steps

1. Register the agent under the name it has in `mandor.yaml`:

   ```console
   $ mandor agent register claude --client claude-code
   registered claude
   ```

   `mandor agent inspect claude` shows its role in each project.

2. Look at the example workflow that `mandor init` wrote:

   ```console
   $ mandor workflow list
   implement: prompt implement, role developer
   ```

3. Write the task in a file and start the workflow. The command prints the ID of the operation:

   ```console
   $ mandor workflow run implement --project example --input-file task=task.md
   op_anfxasckzchl
   ```

   Name the repository with `--repository` when the project has several, and the agent with `--agent` when several have the role. Without `--project`, mandor uses the default project of the agent named with `--agent`; choose it with `mandor project set-default <agent> <project>`.

## Check the result

```console
$ mandor operation status op_anfxasckzchl
op_anfxasckzchl
  state: queued
  project: example
  repository: app
  agent: claude
  workflow: implement
  started: 2026-12-29T11:09:11+00:00 by ada
```

`mandor operation list` shows the 20 newest operations, and `mandor audit show <operation>` everything that happened to one.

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
| `command` | Program and arguments as a list. It receives the prompt on standard input |
| `env` | Names of additional environment variables to pass on, or `NAME=value`. Never a secret |
| `timeout_minutes` | How long the agent may run |
| `instructions` | Text placed before every prompt |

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

The manifest gives the agent no rights. Its default project is only used when `mandor.yaml` already gives the agent a role there.
