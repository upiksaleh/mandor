# Start work with a label on GitHub

At the end of this guide, adding a label to an issue makes an agent work on it.

You need a mandor that can already [run an agent](first-run.md), and admin access to the repository on GitHub.

## Before you start

- **Whoever adds the label starts your agent.** On GitHub this takes the triage role or more. An issue form is the exception: it adds its labels for everybody who opens an issue. That is why mandor ignores a label added by the author of the issue, unless the author is an owner, member, or collaborator.
- **Others write what your agent reads.** For a public repository, set `approval: before_run` in the workflow. mandor then shows you the whole prompt [before any agent starts](multi-step-workflows.md#wait-for-your-approval).
- **Most workflows do not answer on GitHub.** You follow them with the `mandor` command. The example `issue-to-pr` comments on the issue and [opens a pull request](issue-to-pull-request.md).

## Steps

1. Give the workflow a trigger, here in `.mandor/workflow-rules/implement.yaml`. It fills in the inputs of the prompt, so you can still start the same workflow by hand:

   ```yaml
   trigger:
     event: github.issues.labeled
     label: ready-dev
     input:
       task: |
         {{ work_item.title }}

         {{ work_item.body }}
   ```

   [Triggers](operations.md#triggers) lists what the templates can use. `mandor config validate` checks them.

   The label has to exist on GitHub. Make it there, or let mandor [make and look after it](manage-labels.md).

2. Make sure that exactly one agent has the role of the workflow in the project. Nobody is there to choose between two.

3. Make up a secret. GitHub signs every webhook with it, and mandor refuses all others. Never write it in `mandor.yaml`:

   ```sh
   export MANDOR_GITHUB_WEBHOOK_SECRET=$(openssl rand -hex 32)
   ```

4. Start the server in the same shell, and leave it running next to `mandor worker run`:

   ```sh
   mandor server run
   ```

5. Let GitHub reach the server. To try it on your own computer, let the [GitHub CLI](https://docs.github.com/en/webhooks/testing-and-troubleshooting-webhooks/using-the-github-cli-to-forward-webhooks-for-testing) forward the webhooks. GitHub offers this for testing only:

   ```sh
   gh extension install cli/gh-webhook
   gh webhook forward --repo=owner/app --events=issues \
     --url=http://127.0.0.1:8000/webhooks/github --secret="$MANDOR_GITHUB_WEBHOOK_SECRET"
   ```

   For daily use, [run mandor on a server](run-on-a-server.md) with an address on the internet and HTTPS. Then add a webhook in the settings of the repository, with the payload URL `https://<your address>/webhooks/github`, the content type `application/json`, the secret, and only the event "Issues".

6. Add the label to an issue.

## Check the result

```console
$ mandor event list
evt_hircwpcptbqw  2026-12-29T15:23:52+00:00  owner/app#13  ready-dev  example
  implement: AGENT_REQUIRED: name an agent: claude, codex have role developer in project example
evt_2udasrg6w3eh  2026-12-29T15:23:48+00:00  owner/app#9  wontfix  example
  no workflow
evt_t5k4y2klhfkh  2026-12-29T15:23:48+00:00  owner/app#12  ready-dev  example
  implement: op_mahqejlmerj6
```

Each event shows the issue, the label, the project, and below them what came of it: an operation for each workflow, or the reason why there is none. `mandor operation status <operation>` names the issue as well, and `mandor audit show <operation>` who added the label.

The agent works with the text the issue had when the label was added. To let it start again with a newer text, remove the label and add it again.

## When nothing happens

`mandor doctor` tells you when the server does not run, or when a role has no agent or several.

| What you see | What to do |
| --- | --- |
| The event is not listed | Check that `gh webhook forward` still runs, if you use it. Otherwise look at "Recent deliveries" of the webhook on GitHub. The answer 401 means that the secrets differ |
| `waiting` | Start the worker. If it runs, `mandor config validate` shows which workflow file it cannot read |
| `no project` | No project in `mandor.yaml` names this repository as `external_ref` |
| `no workflow` | No trigger names this label |
| An error code | Fix what it says, then remove the label and add it again. mandor handles every delivery once, so sending the webhook again changes nothing |

GitHub does not repeat a webhook that found no server. What to do after an outage depends on how the webhooks reach you:

- **A webhook in the settings of the repository:** send it again with "Redeliver" under "Recent deliveries", within 3 days. An event mandor already has is not stored twice.
- **`gh webhook forward`:** the command ends when the server does not answer, and its webhook disappears from GitHub, so there is nothing to redeliver. Start the server, run the command again, then remove the label and add it again.
