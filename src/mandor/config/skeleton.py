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
  # How mandor signs in to GitHub, to open pull requests and to look after labels. Make a GitHub App
  # for it, or let it act as you, then remove the "# " below:
  # https://github.com/upiksaleh/mandor/blob/main/docs/operations/issue-to-pull-request.md
  # settings:
  #   github:
  #     client_id: Iv23liExample
  #     credential_ref: file://~/.config/mandor/github-app.pem
  #     act_as: {default: bot, push: user}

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
    ".mandor/workflow-rules/issue-to-pr.yaml": """\
version: 1
engine: speckit
# The steps are in .specify/workflows/issue-to-pr/workflow.yml. Change them as you like.
workflow: issue-to-pr
prompt: issue
role: developer
# Nothing to approve before the start: the agents only write code once you approved their plan.
approval: none
# To start it with a label on a GitHub issue as well, remove the "# " below and run the server.
# trigger:
#   event: github.issues.labeled
#   label: ready-dev
#   input:
#     issue: "{{ work_item.external_ref }}"
#     title: "{{ work_item.title }}"
#     body: "{{ work_item.body }}"
""",
    # Texts of an issue or an agent only get into a command through its environment. As a part of
    # the script, a text could run commands of its own, which `strict` rules out.
    ".specify/workflows/issue-to-pr/workflow.yml": """\
# From an issue to a pull request: a plan, your approval, the work, a review, the pull request.
# Every command `mandor github` acts as the identity in mandor.yaml. Add --as user, --as bot, or
# --as user-bot to one of them to choose another.
schema_version: "1.0"
workflow: {id: issue-to-pr, name: Issue to pull request, version: 1.0.0}
inputs:
  mandor_prompt: {type: string, required: true}
  plan_verdict: {type: string}
steps:
  - id: plan
    type: prompt
    integration: claude
    timeout: 900
    capture: true
    prompt: |
      Read this repository, then write a short plan for the issue below. Do not change any file.
      Answer with at most 15 lines. The first two lines must look exactly like this:
      Branch: <feat|fix|docs|refactor|test|chore>/<number of the issue>-<short title with hyphens>
      Commit: <title of the commit, a Conventional Commit of at most 72 characters>

      {{ inputs.mandor_prompt }}

  # Prints the number of the issue, the branch, and the title. Without them, nothing goes on.
  - id: names
    type: shell
    strict: true
    env: {ISSUE: "{{ inputs.mandor_prompt }}", PLAN: "{{ steps.plan.output.stdout }}"}
    run: |
      first() { tr -d '`*' | sed -nE "s|^ *$1 *\\$|\\1|p" | head -n 1; }
      number=$(printenv ISSUE | first 'Issue: .*#([0-9]+)')
      branch=$(printenv PLAN | first 'Branch: *([a-z]+/[a-z0-9]+([.-][a-z0-9]+)*)')
      title=$(printenv PLAN | first 'Commit: *(.*[^ ])')
      [ "$number" ] || { echo "the input issue must look like owner/app#12" >&2; exit 1; }
      [ "$branch" ] || { echo "the plan has no line like Branch: feat/12-short-title" >&2; exit 1; }
      [ "$title" ] || { echo "the plan has no line like Commit: feat: add it" >&2; exit 1; }
      cat <<END
      $number
      $branch
      $title
      END

  - id: approve-plan
    type: gate
    message: "{{ steps.plan.output.stdout }}"
    verdict_input: plan_verdict

  - id: announce
    type: shell
    strict: true
    env: {NAMES: "{{ steps.names.output.stdout }}"}
    run: |
      { read -r number; read -r branch; } <<END
      $NAMES
      END
      mandor github comment "$number" --body-file - <<END
      Work on this has started, on the branch $branch (operation $MANDOR_OPERATION).
      END

  - id: work
    type: prompt
    integration: claude
    timeout: 3600
    prompt: |
      Work on this issue as the approved plan says. Add tests, then run all tests.

      {{ inputs.mandor_prompt }}

      The plan:

      {{ steps.plan.output.stdout }}

  - id: rounds
    type: do-while
    max_iterations: 3
    condition: "{{ 'VERDICT: APPROVED' not in steps.review.output.stdout }}"
    steps:
      - id: review
        type: prompt
        integration: codex
        timeout: 1800
        capture: true
        prompt: |
          Review the uncommitted changes in this repository, which are for the issue below.
          Report only real bugs, and what the issue asks for but is missing, each with its file and
          line. The last line of your answer must be "VERDICT: APPROVED" or "VERDICT: NOT YET".

          {{ inputs.mandor_prompt }}
      - id: unless-approved
        type: if
        condition: "{{ 'VERDICT: APPROVED' not in steps.review.output.stdout }}"
        then:
          - id: fix
            type: prompt
            integration: claude
            timeout: 3600
            prompt: |
              Correct what this review of your changes found, then run all tests.

              {{ steps.review.output.stdout }}

  # Commits the changes, pushes the branch, and opens the pull request. The hooks of the
  # repository run as well, and may take their time.
  - id: pull-request
    type: shell
    strict: true
    timeout: 1800
    env:
      NAMES: "{{ steps.names.output.stdout }}"
      PLAN: "{{ steps.plan.output.stdout }}"
      REVIEW: "{{ steps.review.output.stdout }}"
    run: |
      { read -r number; read -r branch; read -r title; } <<END
      $NAMES
      END
      mandor github pr --branch "$branch" --title "$title" --closes "$number" --body-file - <<END
      ## Plan

      $PLAN

      ## Last review

      $REVIEW

      ---
      Made by mandor in operation $MANDOR_OPERATION.
      END
""",
    ".mandor/prompts/issue.md": """\
---
version: 1
input:
  issue: {type: string, required: true}
  title: {type: string, required: true}
  body: {type: string, required: true}
---
Issue: {{ input.issue }}
Title: {{ input.title }}

{{ input.body }}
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
    ".mandor/agent-profiles/claude-on-host.yaml": """\
# Claude Code directly on this computer, without a sandbox, as when you start it yourself. Use it
# when the sandbox of claude.yaml does not work here, or keeps the agent from running the tests.
#
# In its mode "auto", Claude Code checks what it is about to do, but no system enforces a limit.
# An agent that is misled, for example by the text of an issue, could
# - read all your files, passwords and keys included, and send them somewhere
# - approve its own work, and act as you or as your bot on GitHub
# So only give it work from people you trust.
#
# The file name is the name of the agent. To use this one, name it claude-on-host in mandor.yaml.
version: 1
command: [claude, -p, --permission-mode, auto]
env:
  - SPECKIT_INTEGRATION_CLAUDE_EXTRA_ARGS=--permission-mode auto
timeout_minutes: 60
instructions: |
  Work only in the current folder. Do not commit and do not push.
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
