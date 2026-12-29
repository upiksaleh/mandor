from pathlib import Path

from mandor.domain.common.errors import ErrorCode, MandorError

SKELETON = """\
version: 1

server:
  host: 127.0.0.1
  port: 8000

# Relative paths start at the folder of this file.
storage:
  url: sqlite+aiosqlite:///./var/mandor.db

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
    "workflow-rules/implement.yaml": """\
version: 1
engine: builtin
prompt: implement
# The agent with this role in the project does the work.
role: developer
approval: none
""",
    "prompts/implement.md": """\
---
version: 1
input:
  task: {type: string, required: true}
---
Work on this task in the {{ repository.name }} repository of {{ project.name }}:

{{ input.task }}
""",
    # Without a sandbox `claude -p` refuses shell commands that need a permission, tests included.
    "agent-profiles/claude.yaml": """\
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
# Names of additional environment variables to pass on. Never write a secret here.
env: []
timeout_minutes: 60
instructions: |
  Work only in the current folder. Do not push.
""",
    "agent-profiles/codex.yaml": """\
# The file name is the name of the agent.
version: 1
command: [codex, exec, --sandbox, workspace-write]
# Names of additional environment variables to pass on. Never write a secret here.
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
    folder = path.parent / ".mandor"
    return [
        path,
        *(folder / name for name, text in DEFINITIONS.items() if _create(folder / name, text)),
    ]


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
