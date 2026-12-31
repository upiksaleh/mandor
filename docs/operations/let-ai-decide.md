# Let mandor propose work

Mandor can use an ordinary agent to propose a workflow for a new issue, split a large issue, assess
risk, and suggest prompt improvements. The agent never approves work or bypasses the normal command,
approval, and pull request policy.

## Triage an issue

The built-in `triage` workflow listens for `github.issues.opened`. It returns a structured proposal
with a workflow, labels, reviewers, size, and questions. The workflow names in the answer come from
`may_start` on the `triage` rule. Label names come from declared resources. An answer outside those
choices is rejected.

With the default `auto_start: false`, the proposal only results in a comment. An operator can start
the chosen workflow by commenting on the issue.

```yaml
version: 1
engine: builtin
prompt: triage
role: developer
may_start: [issue-to-pr, split-issue]
trigger:
  event: github.issues.opened
  auto_start: false
```

Set `auto_start: true` only when issues opened by an `OWNER`, `MEMBER`, or `COLLABORATOR` may start
the selected work automatically. Issues from other authors never start automatically.

## Split an issue

The `split-issue` workflow proposes independent sub-issues and their order. The operator approves
the proposal before child work starts. Repeating a step after `resume` uses the same operation and
action keys, so it does not create duplicate sub-issues.

## Risk

The `risk` answer has a `level` of `low`, `medium`, or `high`, plus `reasons`. A risk label alone
cannot pass the merge queue. A queue that uses risk must also restrict the changed `paths`.

## Retrospective

`retrospective` reads failed operations and review findings, then proposes a small change to a prompt
under `.mandor/`. The resulting pull request follows the same approval and merge rules as every
other operation.

## Start a child workflow

A workflow step may run `mandor workflow run <workflow>`. The parent rule must name the child in
`may_start`. Mandor stores the parent and child operation IDs, shows them in `operation status`,
allows at most ten children per parent, and rejects grandchildren. Cancelling a parent leaves its
children alone.

For a scheduled retrospective, let the system cron invoke the normal command:

```sh
mandor workflow run retrospective --project example --input body="..."
```

## Agent script through the gateway

A small Python program can be an agent profile when it writes the answer expected by its profile.
It may call an internal gateway over HTTP, but it still runs through `mandor agent run`, so the
operation, session, token usage, and answer schema remain under Mandor's control.
