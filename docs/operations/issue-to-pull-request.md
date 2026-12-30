# Turn an issue into a pull request

At the end of this guide an agent plans how to solve an issue, you approve the plan, and a pull request follows that a second agent has already reviewed. You also choose who GitHub shows as the author of all that.

You need a mandor that can already [let several agents work on a task](multi-step-workflows.md), and a repository on GitHub to which you can push.

## Before you start

- **You decide twice.** The agents write code only after you approved their plan, and nobody but you merges the pull request.
- **Others write what your agents read.** Start this only for an issue you have read.
- **The agents have to run as you.** When they have [a user of their own](run-on-a-server.md), the steps of a workflow run as that user as well and have no access to mandor, so they cannot act on GitHub.

## Choose who mandor is

Whatever mandor does on GitHub, it does as one of these:

| Identity | Who GitHub shows | What it needs |
| --- | --- | --- |
| `bot` | a bot of your own, such as `octoapp[bot]` | a GitHub App |
| `user` | you | the [GitHub CLI](https://cli.github.com/), signed in with `gh auth login` |
| `user-bot` | you, with a mark of the App | the App, and [a login](#act-as-yourself-through-the-app) |

**Let the bot open the pull requests.** GitHub lets nobody approve a pull request of their own.

1. [Give mandor a bot](manage-labels.md#give-mandor-a-bot), with these repository permissions. If you have one already, add what is missing in its settings, then accept the change where the App is installed:

   | Permission | Access | What for |
   | --- | --- | --- |
   | Issues | Read & write | Issues, comments, and labels |
   | Pull requests | Read & write | Pull requests |
   | Contents | Read-only | To see the branches. Choose **Read & write** if the bot should also commit and push |

2. In `mandor.yaml`, replace the section `plugins` with this one, and fill in the Client ID of your App:

   ```yaml
   plugins:
     enabled: []
     settings:
       github:
         client_id: Iv23liExample
         credential_ref: file://~/.config/mandor/github-app.pem
         act_as: {default: bot, push: user}
   ```

   Under `act_as` you can also name `issue`, `comment`, and `pull_request`. Those you leave out follow `default`. `push`, which includes the commits, never does: without an entry they are yours, made with your own git credentials.

3. Check it. For every identity in use, `mandor doctor` shows the name that GitHub will show:

   ```sh
   mandor doctor
   ```

To try all this without an App, act as yourself. Then the section under `github` is only `act_as: {default: user}`.

## Run it for an issue

`mandor init` wrote the workflow `issue-to-pr`. `mandor workflow inspect issue-to-pr` lists its steps.

1. With a worker running, start it. Give it the number, the title, and the text of the issue:

   ```sh
   echo "The program only says hello. It should also say goodbye." > issue.md
   mandor workflow run issue-to-pr --project example --input issue=owner/app#12 \
     --input title="Say goodbye" --input-file body=issue.md
   ```

2. After a minute or so the plan is there. Find it, read it, and approve it:

   ```sh
   mandor approval list
   mandor approval approve apr_ojytzchgx3ks
   ```

   The first two lines of the plan are the name of the branch and the title of the commit, so you approve these too. If you do not like the plan, use `reject` and start again with a better text.

3. Repeat this until the state is `succeeded`:

   ```sh
   mandor operation status op_z6sgvuk2fdid
   ```

## Check the result

```console
$ mandor operation status op_z6sgvuk2fdid
op_z6sgvuk2fdid
  state: succeeded
  project: example
  repository: app
  agent: claude
  workflow: issue-to-pr
  started: 2026-12-30T13:29:36+00:00 by ada
  pull request: https://github.com/owner/app/pull/13
  ...
  next: review the pull request
```

The bot has commented on the issue that the work started. The pull request closes the issue when you merge it, and shows the plan and the last review. **Read that review.** The second agent looks at the work up to three times, and the pull request is opened even if it was still not content.

`mandor audit show <operation>` names who did each step on GitHub:

```console
$ mandor audit show op_z6sgvuk2fdid
...
2026-12-30T13:35:26+00:00  create_pull_request succeeded, requested by ada
    agent: claude
    runner: local
    actor: github:octoapp[bot]
    summary: https://github.com/owner/app/pull/13
    policy: a step of its workflow asked for it
```

If something fails on the way, correct the cause and run `mandor operation resume <operation>`. It goes on at the step that failed, and makes no commit, comment, or pull request twice.

## Start it with a label

At the end of `.mandor/workflow-rules/issue-to-pr.yaml`, remove the `# ` in front of `trigger` and the lines below it. Then [start work with a label on GitHub](github-labels.md) from its second step on. The issue itself then provides the number, the title, and the text.

## Act as yourself through the App

With the identity `user-bot`, GitHub shows you as the author and marks what the App did for you. It can do no more than both you and the App are allowed to.

1. In the settings of the App, under **Identifying and authorizing users**, select **Enable Device Flow** and save.

2. Log in, open the address in a browser, and enter the code:

   ```console
   $ mandor github login
   Open https://github.com/login/device and enter the code WDJB-MJHT
   logged in; user-bot acts as github:ada via octoapp
   ```

3. Use it, for example with `act_as: {default: bot, comment: user-bot}`.

mandor keeps the login in the folder of the database, where only you can read it, and renews it by itself. After six months without use you have to log in again. `mandor github logout` forgets it. To take the permission back altogether, [revoke it on GitHub](https://docs.github.com/en/apps/using-github-apps/reviewing-and-revoking-authorization-of-github-apps).

## Change the workflow

The steps are in `.specify/workflows/issue-to-pr/workflow.yml`, and [the rules for every workflow](multi-step-workflows.md#write-your-own-workflow) apply. These commands act on GitHub in a `shell` step:

| Command | What it does |
| --- | --- |
| `mandor github issue --title <title> --body-file <file> [--label <label>]` | Opens an issue |
| `mandor github comment <number> --body-file <file>` | Comments on an issue or a pull request |
| `mandor github pr --title <title> --body-file <file> [--branch <name>] [--closes <number>] [--draft]` | Commits what is left with the title as its message, pushes the branch, and opens a pull request into the default branch |
| `mandor github review <number>` | Prints what the newest review with "Request changes" wants, if an owner, member, or collaborator wrote it |

The first three print nothing but the address of what they made, so that another step can use it.

- `--body-file -` reads the text from standard input.
- `--as bot`, `--as user`, or `--as user-bot` chooses the identity for one command. For `pr` this includes the commit and the push.
- **Each of them happens once per operation.** A step that is repeated finds what it made before and prints the same address. So does a second step that asks for exactly the same.
- `pr` uses a pull request that is already open for the branch, and only adds the new commits. It refuses the default branch, and a branch to which somebody else added commits. It never pushes with force.
- Pass texts of issues and agents on with `env`, and set `strict: true`, as the example does. A text inside `run` could run commands of its own.

You can use the same commands yourself, outside of a workflow. Then name the project with `--project`, and the repository with `--repository` if there are several. Asking twice makes two, and `pr` only takes a branch that is on GitHub already.

## When it does not work

| What you see | What to do |
| --- | --- |
| `ACTOR_NOT_AVAILABLE` | mandor cannot sign in as this identity, or the App lacks a permission. The message says which one, and what to do |
| `PUBLISH_POLICY_BLOCKED` | Nothing was pushed, because the name of the branch cannot be used, somebody else added commits to it, or a hook of your repository refused. Correct it, then resume the operation |
| `the plan has no line like Branch:` | The agent did not keep to the form. Resuming would read the same plan again, so start the workflow once more |
| `refusing to allow a GitHub App to create or update workflow` | The work changes a file in `.github/workflows/`, which the bot may not push. Leave `push` to `user` |
| `mandor: not found` | The steps look for `mandor` where the worker does. Start the worker from a shell in which `mandor` works |
