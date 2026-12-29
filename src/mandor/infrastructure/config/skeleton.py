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
#       claude-vps:
#         role: developer
"""


def write_skeleton(path: Path) -> Path:
    """Write a starting configuration. An existing file is never touched."""
    path = path.absolute()
    try:
        with path.open("x", encoding="utf-8") as file:
            file.write(SKELETON)
    except FileExistsError:
        raise MandorError(
            ErrorCode.CONFIG_INVALID, f"{path} already exists and was left unchanged"
        ) from None
    except OSError as error:
        raise MandorError(
            ErrorCode.CONFIG_INVALID, f"cannot write {path}: {error.strerror}"
        ) from error
    return path
