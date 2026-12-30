from pathlib import Path

from mandor.sdk.errors import ErrorCode, MandorError

SKELETON = """\
version: 1

server:
  host: 127.0.0.1
  port: 8000

# Relative paths start at the folder of this file.
storage:
  url: sqlite+aiosqlite:///./var/mandor.db

# Plugins that came with mandor always run. A plugin you installed only runs when it is named here,
# with the same rights as mandor itself.
plugins:
  enabled: []

# Agents run as you. On a server, give them a system user of their own and remove the "# " below:
# https://github.com/upiksaleh/mandor/blob/main/docs/operations/run-on-a-server.md
# runner:
#   run_as: mandor-agent

# Labels on GitHub that mandor makes and keeps like this. Remove the "# " below, then see what
# `mandor resource plan` would do. This needs a way to sign in to GitHub:
# https://github.com/upiksaleh/mandor/blob/main/docs/operations/manage-labels.md
# resources:
#   desired:
#     - provider: github
#       kind: label
#       project: example
#       name: ready-dev
#       spec:
#         color: "1D76DB"
#         description: Work item is ready for development

# This file is the only place that creates projects and gives agents a role.
# Never put a token or another secret in it.
#
# Remove the leading "# " below and fill in your own project.
# projects:
#   example:
#     repositories:
#       app:
#         provider: github
#         external_ref: owner/app
#         role: public
#         default_branch: main
#         working_directory: /srv/mandor/repos/app
#     agents:
#       claude:
#         role: developer
"""


DEFINITIONS = {
    ".mandor/workflow-rules/implement.yaml": """\
version: 1
engine: builtin
prompt: implement
# The agent with this role in the project does the work.
role: developer
approval: none
# To start it with a label on a GitHub issue as well, remove the "# " below and run the server.
# trigger:
#   event: github.issues.labeled
#   label: ready-dev
#   input:
#     task: |
#       {{ work_item.title }}
#
#       {{ work_item.body }}
""",
    ".mandor/workflow-rules/feature.yaml": """\
version: 1
engine: speckit
# The steps are in .specify/workflows/feature/workflow.yml. They get the prompt as mandor_prompt.
workflow: feature
prompt: implement
# The profile of the agent with this role gives the instructions, environment, and time limit.
role: developer
approval: none
""",
    ".specify/workflows/feature/workflow.yml": """\
schema_version: "1.0"
workflow: {id: feature, name: Feature, version: 1.0.0}
inputs:
  mandor_prompt: {type: string, required: true}
steps:
  - id: implement
    type: prompt
    integration: claude
    timeout: 3600
    prompt: "{{ inputs.mandor_prompt }}"
  - id: review
    type: prompt
    integration: codex
    timeout: 1800
    capture: true
    prompt: >-
      Review the changes on this branch, including uncommitted ones.
      Report only real bugs, each with its file and line.
  - id: fix
    type: prompt
    integration: claude
    timeout: 3600
    prompt: "Fix these review findings. If there are none, change nothing.\\n\\n\
{{ steps.review.output.stdout }}"
""",
    ".mandor/prompts/implement.md": """\
---
version: 1
input:
  task: {type: string, required: true}
---
Work on this task in the {{ repository.name }} repository of {{ project.name }}:

{{ input.task }}
""",
    # Without a sandbox `claude -p` refuses shell commands that need a permission, tests included.
    ".mandor/agent-profiles/claude.yaml": """\
# The file name is the name of the agent.
version: 1
command:
  - claude
  - -p
  - --permission-mode
  - acceptEdits
  - --settings
  - >-
    {"sandbox": {"enabled": true, "autoAllowBashIfSandboxed": true,
    "allowUnsandboxedCommands": false, "failIfUnavailable": true}}
# Additional environment variables: NAME to pass one on, or NAME=value. Never write a secret here.
env:
  # Spec Kit builds its own command and adds these options, so its steps get the sandbox too.
  - >-
    SPECKIT_INTEGRATION_CLAUDE_EXTRA_ARGS=--permission-mode acceptEdits
    --settings '{"sandbox": {"enabled": true, "autoAllowBashIfSandboxed": true,
    "allowUnsandboxedCommands": false, "failIfUnavailable": true}}'
timeout_minutes: 60
instructions: |
  Work only in the current folder. Do not push.
""",
    ".mandor/agent-profiles/codex.yaml": """\
# The file name is the name of the agent.
version: 1
command: [codex, exec, --sandbox, workspace-write]
# Additional environment variables: NAME to pass one on, or NAME=value. Never write a secret here.
env: []
timeout_minutes: 60
instructions: |
  Work only in the current folder. Do not push.
""",
}


def write_skeleton(path: Path) -> list[Path]:
    """Write a starting configuration and return the new files. Existing ones are never touched."""
    path = path.absolute()
    if not _create(path, SKELETON):
        raise MandorError(ErrorCode.CONFIG_INVALID, f"{path} already exists and was left unchanged")
    files = {path.parent / name: text for name, text in DEFINITIONS.items()}
    return [path, *(file for file, text in files.items() if _create(file, text))]


def _create(path: Path, text: str) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as file:
            file.write(text)
    except FileExistsError:
        return False
    except OSError as error:
        raise MandorError(
            ErrorCode.CONFIG_INVALID, f"cannot write {path}: {error.strerror}"
        ) from error
    return True
