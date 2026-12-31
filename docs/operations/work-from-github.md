# Work from GitHub

After setup, you can approve a plan, ask for a review and follow a CI fix from the
issue and pull request. The server and worker stay on the machine that runs mandor.
Merge in GitHub yourself. This version does not queue `/mandor merge` requests.

## Set up the repository once

Start with [Turn an issue into a pull request](issue-to-pull-request.md). You need
a registered developer, a clone with a writable `origin`, Spec Kit, and the agents
in your profiles. These workflows call mandor from their steps, so leave
`runner.run_as` unset. Only use them with repositories and agents you trust.

For an existing installation, run `mandor db migrate` with the new version.
Run `mandor init` in an empty directory to get fresh examples. Compare them with
your own files before copying the new rules, prompts and workflows.

1. Install the Apps on the repository. Accept any new permissions in the installation
   settings. Keep both private keys outside the repository. The second App is
   only needed to give a verdict on a pull request opened by the main App.

   | App | Repository permissions | Purpose |
   | --- | --- | --- |
   | Main | Issues and Pull requests, read and write | Read events, update status comments, open pull requests and request reviews |
   | Main | Contents, read | Read branches. Give it write access if you set `act_as.push: bot` |
   | Main | [Checks](https://docs.github.com/en/rest/checks/runs#list-check-runs-for-a-git-reference) and [Actions](https://docs.github.com/en/rest/actions/workflow-jobs#download-job-logs-for-a-workflow-run), read | Poll check runs and download failed job logs |
   | Reviewer | [Pull requests](https://docs.github.com/en/rest/pulls/reviews#create-a-review-for-a-pull-request), read and write | Submit a review as a different author |

2. Merge these settings into `mandor.yaml`. Replace the example names, paths and
   Client IDs. List only accounts you trust to run workflows and approve work.
   Keep your existing repository and agent entries. Here the main App
   opens pull requests and your local git credentials push the commits.

```yaml
plugins:
  settings:
    github:
      events: poll
      client_id: Iv23liExample
      credential_ref: file://~/.config/mandor/github-app.pem
      act_as: {default: bot, push: user}
      bots:
        reviewer:
          client_id: Iv23liReviewer
          credential_ref: file://~/.config/mandor/reviewer.pem
projects:
  example:
    operators: ["github:ada"]
    status_comments: true
    repositories:
      app:
        provider: github
        external_ref: owner/app
        role: public
        default_branch: main
        working_directory: /home/ada/app
    agents:
      claude: {role: developer}
```

3. In `.mandor/workflow-rules/`, remove the leading `# ` from `trigger:` and
   the lines below it in the rules you want to use.

   | Rule | What starts it |
   | --- | --- |
   | `issue-to-pr.yaml` | Add `ready-dev` to an issue |
   | `review-pr.yaml` | Add `review` to a pull request in the same repository |
   | `fix-ci.yaml` | Checks finish with a failure on a pull request opened by the main bot |

   Create the two labels in GitHub if they are missing. For a different workflow
   on a label such as `docs`, give that workflow its own rule and label.

4. In `.specify/workflows/review-pr/workflow.yml`, add `--as reviewer` to
   the submit step so the second App posts the verdict.

   ```sh
   printf '%s\n' "$REVIEW" | mandor github submit-review "$number" --as reviewer
   ```

   Here `reviewer` after `--as` names the GitHub App. The reviewer **profiles**
   choose which agents read the code. To run two, copy
   `.mandor/agent-profiles/reviewer.yaml` to `security.yaml` beside it and add
   `instructions: Check access controls.` to the copy. In `.mandor/prompts/review-pr.md`
   change `default('reviewer')` to `default('reviewer,security')`.

5. Run `mandor config validate` and `mandor doctor`. Check the bot identity and
   the Checks and Actions permissions for the main App. Start `mandor server run` and
   `mandor worker run` in separate terminals or services. Wait for the first
   poll before adding a label. The server polls every 30 seconds and ignores
   webhooks in this mode. With webhooks instead, subscribe to issue comments
   as well as issues and pull requests. CI fixes require polling.

## Approve a plan

Add `ready-dev` to an issue. The bot updates one status comment per operation.
It shows the workflow, state, latest agent step when available, and the resulting
pull request or failure code. A workflow may also post a separate announcement.
If GitHub is unavailable, the worker retries the latest status.

**Anyone who can read the thread can read the approval text.** Enable
`status_comments` only where prompts, commands, plans and worktree paths may be
shared. Leave secrets out of prompts, issues and CI output.

When the author is outside the project, read and approve the full prompt first.
Then wait for the plan in the updated comment. Check its branch, commit title
and proposed changes. Post a **new** comment with `/mandor approve` on the
first line. Wait for the pull request link.

Comment commands use `operators` and need no workflow trigger of their own.
Without `operators` they are off. A bot, a quoted command, an edit
or a comment by anyone else cannot decide an approval. A decision must come
after the full approval appears. If the text is too long, status comments are
off, or the decision expires, use the [CLI](multi-step-workflows.md).
Check the status comment for a refused command and `mandor event list` for
ignored commands.

| First line on the issue or pull request | Result |
| --- | --- |
| `/mandor approve` | Continue past the displayed approval for this work item |
| `/mandor reject` | Reject the approval and cancel the operation |
| `/mandor revise cover empty lists` | Replace the waiting operation with a new one using the same workflow and worktree. Its prompt must declare `input.feedback` |
| `/mandor stop` | Cancel an active operation |
| `/mandor retry` | Resume a failed operation. An expired approval requires a new decision |
| `/mandor run issue-to-pr` | Start the named workflow with input from this work item |
| `/mandor review` or `/mandor review security` | Start `review-pr` with its default profiles or one named profile |
| `/mandor merge` | Add this pull request to its [merge queue](merge-queue.md) |

## Read the review and check the fix

Add `review` to a pull request, including one opened by a teammate.
The workflow runs the equivalent of `mandor review --by reviewer,security --need all`
when you configure the two profiles above. The reviewers run together in one
worktree. A file change fails the step. A failed reviewer contributes no approval.
Use `--need any` or a number to change how many approvals you need.

Look for one review with a summary per profile. Findings on visible lines appear
inline. The review body includes the rest. If the submitting identity opened
the pull request, it can only leave a review comment. For human reviewers, add
`--reviewers ada,grace` to the workflow's `mandor github pr` command or use
`mandor github request-review 12 --reviewers ada,grace` in a later step.

If a check fails, wait until all checks on the latest commit finish.
`fix-ci` receives the check names, links and up to 20,000 characters in total,
including the end of available job logs. The developer resumes its session
when available. After a reviewer approves the fix, look for a new commit on
the **same branch**. Check the new commit in GitHub's Checks tab.
A successful `fix-ci` operation means the fix was published. Only the checks on that
commit tell you whether CI is green.

A failed commit triggers at most one fix. The example limits `fix-ci` to three
operations per work item, including failed or cancelled attempts. If it stops,
inspect the failed check and the status comment before choosing what to do next.
