# Merge one pull request at a time

Use a queue when changes that pass separately could fail together. The worker
updates each branch against the latest default branch and waits for checks on
that exact commit before merging it as the bot. Other repositories have their
own queues. Repositories without a `merge` section are left alone.

## Set up the repository

Start with [Work from GitHub](work-from-github.md). Give the main GitHub App
read and write access to Contents, Pull requests and Issues, plus read access
to Checks. Install it on the target repository. Use a local clone with
`origin` and a git version that supports `git merge-tree --write-tree`.
Enable the chosen merge method on GitHub. Make CI run on each pull request
update, including updates made by the App.

Run `mandor db migrate` on upgrades. Run `mandor init` in an empty folder to
get the latest examples. Copy missing rules, prompts and Spec Kit workflows
for `resolve-conflict` and `fix-ci` into your installation. These workflows
need the developer and reviewer profiles, a registered developer, and access
to the operator's mandor installation from the workflow.

Adapt these sections in `mandor.yaml`. Keep your existing GitHub credentials
and other settings.

```yaml
worker:
  parallel: 3
  per_agent: {claude: 2}
projects:
  example:
    operators: [github:ada, github:jo]
    agents:
      claude: {role: developer}
    repositories:
      app:
        provider: github
        external_ref: owner/app
        role: public
        default_branch: main
        working_directory: /srv/mandor/repos/app
        merge:
          method: squash
          checks: [unit]
          enter_when:
            - {approved_by: 2}
            - {approved_by: [ada], paths: ["docs/**"]}
          on_conflict: resolve-conflict
          on_failure: fix-ci
```

The first rule covers code with two operator approvals. The second lets Ada
approve a documentation-only change alone. Every file must match, including
both names of a renamed file. Each row is an alternative and all conditions
in it must hold. A named reviewer can also be a configured bot, such as
`approved_by: [reviewer]`. Only approvals on the current head count. An
update by the queue preserves them only when the parents and tree match the
expected merge.

To require a label as well as approval, put both on one row, for example
`{approved_by: 1, label: ready-merge}`. Only operators and configured bots
can apply a qualifying label. Use `enter_when: []` for manual entry only.

Choose `squash`, `merge` or `rebase`. For a merge or squash commit, mandor
sends the pull request title and an empty body. A rebase keeps individual
commit messages. Name checks that must pass, use `all` to require at least
one check and success on every check, or use `[]` for a repository without
CI. A running or failed check still blocks merging.

Run `mandor config validate`, then restart the worker. The example lets it
run three operations at once, up to two for the agent named `claude`. By
default it runs one. Work on the same issue and pull request stays in order.
Use `mandor operation list --state running` to see the active operations.

## Watch and control the queue

```sh
mandor merge list
mandor merge pause
mandor merge add 42
mandor merge remove 42
mandor merge pause --resume
```

Use `--project example --repository app` to select a queue if several are
configured. The list shows each decision and an audit ID for queued work.
Pass that ID to `mandor audit show`. Pausing persists across restarts. It
cannot recall a request already sent to GitHub.

An operator can also comment `/mandor merge` on the pull request. Like
`add`, this replaces the entry conditions for that head. Drafts, forks,
unresolved requests for changes and failed checks still block it. The
worker rechecks the policy and sends the tested head SHA to GitHub.
Keep other writers off the default branch during merges. GitHub checks the
head atomically, but another writer could advance the base between the last
read and the merge request.

## When a pull request leaves the queue

Check the bot's comment and `mandor merge list`. A conflict starts
`on_conflict`. Failed checks or a wait of 60 minutes start `on_failure`.
Omit either workflow to handle that case yourself. If you use the queue
for CI repairs, leave the separate `fix-ci` event trigger disabled so one
failure only asks for one repair.

The conflict workflow fetches the default branch, starts a merge in the
shared worktree and asks the developer to resolve it and run tests. The
reviewer checks the staged result before publication. Adapt this workflow
to your project's test commands. Review the new commit on GitHub before
letting it back in. A previous manual request or approval no longer applies.
