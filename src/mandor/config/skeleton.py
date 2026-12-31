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
  # Keep logs of completed operations this many days.
  keep_logs: 30d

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

  # Optional entries under github for polling and a separate reviewer App.
  # See docs/operations/work-from-github.md for permissions and comment commands.
  #     events: poll
  #     bots:
  #       reviewer:
  #         client_id: Iv23liReviewer
  #         credential_ref: file://~/.config/mandor/reviewer.pem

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
# To enable comment commands and share approval text, add these entries to your project
# with the GitHub logins you trust:
#     operators: ["github:octocat"]
#     status_comments: true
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
# To see the whole prompt and decide before every start, add this line: approval: before_run
#
# To start it with a label on a GitHub issue as well, remove the "# " below and run the server. Then
# you only decide first when somebody without a say in the repository wrote the issue.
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
# To start it with a label on a GitHub issue as well, remove the "# " below and run the server. The
# agents only write code once you approved their plan. When somebody without a say in the
# repository wrote the issue, you also decide before the first agent reads it.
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
# Who the developer and the reviewer are is up to their files in .mandor/agent-profiles.
# Every command `mandor github` acts as the identity in mandor.yaml. Add --as user, --as bot, or
# --as user-bot to one of them to choose another.
schema_version: "1.0"
workflow: {id: issue-to-pr, name: Issue to pull request, version: 1.0.0}
inputs:
  mandor_prompt: {type: string, required: true}
  plan_verdict: {type: string}
steps:
  - id: plan
    type: shell
    strict: true
    timeout: 3900
    env: {ISSUE: "{{ inputs.mandor_prompt }}"}
    run: |
      mandor agent run developer <<END
      Read this repository, then write a short plan for the issue below. Do not change any file.
      Answer with at most 15 lines. The first two lines must look exactly like this:
      Branch: <feat|fix|docs|refactor|test|chore>/<number of the issue>-<short title with hyphens>
      Commit: <title of the commit, a Conventional Commit of at most 72 characters>

      $ISSUE
      END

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
    type: shell
    strict: true
    timeout: 3900
    env: {ISSUE: "{{ inputs.mandor_prompt }}", PLAN: "{{ steps.plan.output.stdout }}"}
    run: |
      mandor agent run developer <<END
      Work on this issue as the approved plan says. Add tests, then run all tests.

      $ISSUE

      The plan:

      $PLAN
      END

  - id: rounds
    type: do-while
    max_iterations: 3
    condition: "{{ steps.review.output.data.verdict != 'approve' }}"
    steps:
      - id: review
        type: shell
        strict: true
        timeout: 3900
        output_format: json
        env: {ISSUE: "{{ inputs.mandor_prompt }}"}
        run: |
          mandor agent run reviewer <<END
          Review the uncommitted changes in this repository, which are for the issue below.
          Report only real bugs, and what the issue asks for but is missing. Start the text of
          each finding with its file and line.

          $ISSUE
          END
      - id: unless-approved
        type: if
        condition: "{{ steps.review.output.data.verdict != 'approve' }}"
        then:
          - id: fix
            type: shell
            strict: true
            timeout: 3900
            env: {ISSUE: "{{ inputs.mandor_prompt }}", REVIEW: "{{ steps.review.output.stdout }}"}
            run: |
              mandor agent run developer <<END
              Correct what this review of your uncommitted changes found, then run all tests.

              $REVIEW

              The changes are for this issue:

              $ISSUE
              END

  # Commits the changes, pushes the branch, and opens the pull request. The hooks of the
  # repository run as well, and may take their time.
  - id: pull-request
    type: shell
    strict: true
    timeout: 1800
    env:
      NAMES: "{{ steps.names.output.stdout }}"
      PLAN: "{{ steps.plan.output.stdout }}"
      REVIEW: "{{ steps.review.output.data.summary }}"
      FINDINGS: "{{ steps.review.output.data.findings | map('text') | join('\\n- ') }}"
    run: |
      { read -r number; read -r branch; read -r title; } <<END
      $NAMES
      END
      mandor github pr --branch "$branch" --title "$title" --closes "$number" --body-file - <<END
      ## Plan

      $PLAN

      ## Last review

      $REVIEW
      ${FINDINGS:+- $FINDINGS}

      ---
      Made by mandor in operation $MANDOR_OPERATION.
      END
""",
    ".mandor/workflow-rules/revise-pr.yaml": """\
version: 1
engine: speckit
# The steps are in .specify/workflows/revise-pr/workflow.yml. Change them as you like.
workflow: revise-pr
prompt: review
role: developer
# How often this may start for the same pull request. After that, mandor says so there.
max_runs: 5
# To start it when you choose "Request changes" for a pull request, remove the "# " below and run
# the server. Reviews of people without a say in the repository start nothing.
# trigger:
#   event: github.pull_request.changes_requested
#   input:
#     pull_request: "{{ work_item.external_ref }}"
#     title: "{{ work_item.title }}"
#     review: "{{ review.body }}"
#     comments: "{{ review.comments }}"
""",
    ".specify/workflows/revise-pr/workflow.yml": """\
# From "Request changes" to new commits: the developer makes the changes, the reviewer looks at
# them, and the pull request gets both. It works in the worktree of the pull request, where the
# developer and the reviewer go on with the sessions they had, if those are not too old.
schema_version: "1.0"
workflow: {id: revise-pr, name: Revise a pull request, version: 1.0.0}
inputs:
  mandor_prompt: {type: string, required: true}
steps:
  - id: revise
    type: shell
    strict: true
    timeout: 3900
    env: {REQUEST: "{{ inputs.mandor_prompt }}"}
    run: |
      mandor agent run developer <<END
      A reviewer asks for changes in the pull request below. Its code is in this folder. Make all
      of the changes, then run all tests. Answer with a few lines for the reviewer: what you
      changed, and why wherever you did something else. They will read it once your changes are
      committed and pushed, which is not up to you. The last line must look exactly like this:
      Commit: <title of the commit, a Conventional Commit of at most 72 characters>

      $REQUEST
      END

  - id: rounds
    type: do-while
    max_iterations: 3
    condition: "{{ steps.review.output.data.verdict != 'approve' }}"
    steps:
      - id: review
        type: shell
        strict: true
        timeout: 3900
        output_format: json
        env: {REQUEST: "{{ inputs.mandor_prompt }}"}
        run: |
          mandor agent run reviewer <<END
          Review the uncommitted changes in this repository. They answer the request for changes
          below. Report only real bugs, and what was asked for but is missing. Start the text of
          each finding with its file and line.

          $REQUEST
          END
      - id: unless-approved
        type: if
        condition: "{{ steps.review.output.data.verdict != 'approve' }}"
        then:
          - id: fix
            type: shell
            strict: true
            timeout: 3900
            env:
              REQUEST: "{{ inputs.mandor_prompt }}"
              REVIEW: "{{ steps.review.output.stdout }}"
            run: |
              mandor agent run developer <<END
              Correct what this review of your uncommitted changes found, then run all tests.

              $REVIEW

              The changes answer this request:

              $REQUEST
              END

  # Commits the changes, pushes them to the branch of the pull request, and answers there.
  - id: answer
    type: shell
    strict: true
    timeout: 1800
    env:
      REQUEST: "{{ inputs.mandor_prompt }}"
      ANSWER: "{{ steps.revise.output.stdout }}"
      REVIEW: "{{ steps.review.output.data.summary }}"
      FINDINGS: "{{ steps.review.output.data.findings | map('text') | join('\\n- ') }}"
    run: |
      first() { tr -d '`*' | sed -nE "s|^ *$1 *\\$|\\1|p" | head -n 1; }
      number=$(printenv REQUEST | first 'Pull request: .*#([0-9]+)')
      title=$(printenv ANSWER | first 'Commit: *(.*[^ ])')
      [ "$number" ] || { echo "the input pull_request must look like owner/app#12" >&2; exit 1; }
      text=$(cat <<END
      $ANSWER

      ## Last review

      $REVIEW
      ${FINDINGS:+- $FINDINGS}

      ---
      Made by mandor in operation $MANDOR_OPERATION.
      END
      )
      printf '%s\\n' "$text" |
        mandor github pr --title "${title:-Make the requested changes}" --body-file -
      printf '%s\\n' "$text" | mandor github comment "$number" --body-file -
""",
    ".mandor/workflow-rules/review-pr.yaml": """\
version: 1
engine: speckit
workflow: review-pr
prompt: review-pr
role: developer
# Add the `review` label to start this workflow, including a PR opened by a person.
approval: untrusted
# trigger:
#   event: github.pull_request.labeled
#   label: review
#   input:
#     pull_request: "{{ work_item.external_ref }}"
#     title: "{{ work_item.title }}"
""",
    ".mandor/workflow-rules/resolve-conflict.yaml": """\
version: 1
engine: speckit
workflow: resolve-conflict
prompt: resolve-conflict
role: developer
max_runs: 3
approval: untrusted
""",
    ".mandor/prompts/resolve-conflict.md": """\
---
version: 1
input:
  pull_request: {type: string, required: true}
  default_branch: {type: string, required: true}
  title: {type: string, required: true}
---
Base branch: {{ input.default_branch }}
Pull request: {{ input.pull_request }}
Title: {{ input.title }}
""",
    ".specify/workflows/resolve-conflict/workflow.yml": """\
schema_version: "1.0"
workflow: {id: resolve-conflict, name: Resolve a merge conflict, version: 1.0.0}
inputs:
  mandor_prompt: {type: string, required: true}
steps:
  - id: merge
    type: shell
    strict: true
    timeout: 600
    env: {REQUEST: "{{ inputs.mandor_prompt }}"}
    run: |
      set -eu
      base=$(printenv REQUEST | sed -n 's/^Base branch: //p' | head -1)
      git check-ref-format "refs/heads/$base"
      git fetch --no-tags origin "refs/heads/$base"
      git merge --no-commit --no-ff FETCH_HEAD || test -n "$(git ls-files -u)"
  - id: resolve
    type: shell
    strict: true
    timeout: 3900
    env: {REQUEST: "{{ inputs.mandor_prompt }}"}
    run: |
      set -eu
      mandor agent run developer <<END
      Resolve the merge conflicts in the current folder. Preserve the intent of both sides.
      Run the project tests and report their results. Do not commit or push.

      $REQUEST
      END
      git add --all
      git diff --cached --check
  - id: review
    type: shell
    strict: true
    timeout: 3900
    output_format: json
    env: {REQUEST: "{{ inputs.mandor_prompt }}", REPORT: "{{ steps.resolve.output.stdout }}"}
    run: |
      mandor agent run reviewer <<END
      Review the staged resolution against both HEAD and MERGE_HEAD. Check the tests.
      $REQUEST
      $REPORT
      END
  - id: publish
    type: shell
    strict: true
    timeout: 1800
    env:
      VERDICT: "{{ steps.review.output.data.verdict }}"
      REPORT: "{{ steps.review.output.stdout }}"
    run: |
      [ "$VERDICT" = approve ] || { echo "the reviewer requested changes" >&2; exit 1; }
      printf '%s\\n' "$REPORT" | mandor github pr --title "fix: resolve conflict" --body-file -
""",
    ".mandor/workflow-rules/fix-ci.yaml": """\
version: 1
engine: speckit
workflow: fix-ci
prompt: fix-ci
role: developer
max_runs: 3
approval: untrusted
# trigger:
#   event: github.checks.failed
#   input:
#     pull_request: "{{ work_item.external_ref }}"
#     title: "{{ work_item.title }}"
#     checks: "{{ checks.summary }}"
""",
    ".specify/workflows/review-pr/workflow.yml": """\
schema_version: "1.0"
workflow: {id: review-pr, name: Review pull request, version: 1.0.0}
inputs:
  mandor_prompt: {type: string, required: true}
steps:
  - id: review
    type: shell
    strict: true
    timeout: 3900
    output_format: json
    env: {REQUEST: "{{ inputs.mandor_prompt }}"}
    run: |
      profiles=$(printenv REQUEST | sed -n 's/^Reviewers: //p' | head -n 1)
      mandor review --by "$profiles" --need all <<END
      Review pull request $REQUEST. Inspect the current changes and report only real findings.
      END
  - id: submit
    type: shell
    strict: true
    timeout: 600
    env: {REQUEST: "{{ inputs.mandor_prompt }}", REVIEW: "{{ steps.review.output.stdout }}"}
    run: |
      number=$(printenv REQUEST | sed -nE 's/^Pull request: .*#([0-9]+)$/\\1/p' | head -n 1)
      [ "$number" ] || { echo "expected a pull request like owner/app#12" >&2; exit 1; }
      printf '%s\\n' "$REVIEW" | mandor github submit-review "$number"
""",
    ".specify/workflows/fix-ci/workflow.yml": """\
schema_version: "1.0"
workflow: {id: fix-ci, name: Fix CI, version: 1.0.0}
inputs:
  mandor_prompt: {type: string, required: true}
steps:
  - id: fix
    type: shell
    strict: true
    timeout: 3900
    env: {REQUEST: "{{ inputs.mandor_prompt }}"}
    run: |
      mandor agent run developer <<END
      Fix the failing checks in this pull request. Keep working on the current branch, run the
      relevant tests, and explain what you changed.

      $REQUEST
      END
  - id: review
    type: shell
    strict: true
    timeout: 3900
    output_format: json
    env: {REQUEST: "{{ inputs.mandor_prompt }}"}
    run: |
      mandor agent run reviewer <<END
      Review the changes that fix the failing checks below. Report only real bugs.

      $REQUEST
      END
  - id: publish
    type: shell
    strict: true
    timeout: 1800
    env:
      REVIEW: "{{ steps.review.output.stdout }}"
      VERDICT: "{{ steps.review.output.data.verdict }}"
    run: |
      [ "$VERDICT" = approve ] || { echo "the reviewer requested changes" >&2; exit 1; }
      mandor github pr --title "fix: make CI pass" --body-file - <<END
      CI was failing and mandor applied a fix on the existing pull request branch.

      $REVIEW
      END
""",
    ".mandor/prompts/review.md": """\
---
version: 1
input:
  pull_request: {type: string, required: true}
  title: {type: string, required: true}
  review: {type: string, required: true}
  comments: {type: string, required: true}
---
Pull request: {{ input.pull_request }}
Title: {{ input.title }}
Its changes so far: git diff origin/{{ repository.default_branch }}...HEAD

The review:

{{ input.review }}

{{ input.comments }}
""",
    ".mandor/prompts/review-pr.md": """\
---
version: 1
input:
  pull_request: {type: string, required: true}
  title: {type: string, required: true}
  profile: {type: string, required: false}
---
Pull request: {{ input.pull_request }}
Reviewers: {{ input.profile | default('reviewer') }}
Title: {{ input.title }}
Its changes so far: git diff origin/{{ repository.default_branch }}...HEAD
""",
    ".mandor/prompts/fix-ci.md": """\
---
version: 1
input:
  pull_request: {type: string, required: true}
  title: {type: string, required: true}
  checks: {type: string, required: true}
---
Pull request: {{ input.pull_request }}
Title: {{ input.title }}
Failing checks:
{{ input.checks }}
""",
    ".mandor/prompts/issue.md": """\
---
version: 1
input:
  issue: {type: string, required: true}
  feedback: {type: string, required: false}
  title: {type: string, required: true}
  body: {type: string, required: true}
---
Issue: {{ input.issue }}
Title: {{ input.title }}

{{ input.body }}
{% if input.feedback is defined %}
Changes requested by the operator:
{{ input.feedback }}
{% endif %}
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
    ".mandor/agent-profiles/developer.yaml": """\
# The developer in the workflows issue-to-pr and revise-pr, whose steps ask it with the command
# `mandor agent run developer`. The client is its program, and args are more options for that.
#
# Without a sandbox, args are: [--permission-mode, auto]. Read claude-on-host.yaml before that.
version: 2
client: claude-code
# model: opus
# effort: high
args:
  - --permission-mode
  - acceptEdits
  - --settings
  - >-
    {"sandbox": {"enabled": true, "autoAllowBashIfSandboxed": true,
    "allowUnsandboxedCommands": false, "failIfUnavailable": true}}
# Each step goes on where the last one ended, also when a review on GitHub asks for changes later.
# After this time a new session starts, because the agent has to pay the full price again for all
# it knows from the old one. To go on even then, add when_expired: resume
session: {reuse_within: 55m}
timeout_minutes: 60
instructions: |
  Work only in the current folder. Do not commit and do not push.
""",
    ".mandor/agent-profiles/reviewer.yaml": """\
# The reviewer in the workflows issue-to-pr and revise-pr. To let Claude Code do this as well,
# write client: claude-code, and args: [--permission-mode, plan]
version: 2
client: codex
args: [--sandbox, read-only]
# Its answer is a verdict, a summary, and the findings, in a form that a workflow can act on.
output: review
session: {reuse_within: 55m}
timeout_minutes: 30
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
