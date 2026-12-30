# Keep labels on GitHub as you describe them

At the end of this guide, mandor makes the labels you describe in `mandor.yaml`, notices when somebody changes them, and GitHub shows a bot of your own as the one who did it.

You need an [installed mandor](install.md) with a project in `mandor.yaml`, and a repository on GitHub that belongs to you or to an organization you own.

## Before you start

- **Nothing changes on GitHub by itself.** Only `mandor resource apply` and `update` change labels. They show you what they would do and ask first.
- **mandor never deletes a label.** When you remove one from `mandor.yaml`, it stays on GitHub.
- **What somebody else made is safe.** mandor overwrites a label it did not make only when you pass `--adopt`.
- **mandor never gives the credential to an agent.** Only the `mandor` command uses it, when you run it. But an agent that runs as you can read the file it is in, unless you [give agents a user of their own](run-on-a-server.md).

## Give mandor a bot

A [GitHub App](https://docs.github.com/en/apps/creating-github-apps/about-creating-github-apps/about-creating-github-apps) is an identity of its own with exactly the rights you choose. You need one for all your repositories. To only try mandor out, [a token](#use-a-token-instead) is faster.

1. On GitHub, click your profile picture, then **Settings**, **Developer settings**, **GitHub Apps**, and **New GitHub App**. For an organization, open its settings instead of yours. Fill in only this:

   | Field | What to enter |
   | --- | --- |
   | GitHub App name | The name of your bot. It appears next to each change, has at most 34 characters, and must not exist on GitHub yet |
   | Homepage URL | Any address, such as that of your repository |
   | Webhook: **Active** | Deselect it |
   | Permissions, under the repository permissions: **Issues** | **Read & write**. To [open pull requests](issue-to-pull-request.md#choose-who-mandor-is) as well, choose the others now, too |
   | Where can this GitHub App be installed? | **Only on this account** |

   Then click **Create GitHub App**. [GitHub describes every field](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/registering-a-github-app).

2. Note the **Client ID** on the page that opens. It is not the App ID.

3. In the left sidebar click **Key pairs**, then **New key**. Your browser downloads a file that ends in `.pem`. Move it to a place that only you can read:

   ```sh
   mkdir -p ~/.config/mandor
   mv ~/Downloads/<downloaded file>.pem ~/.config/mandor/github-app.pem
   chmod 600 ~/.config/mandor/github-app.pem
   ```

   Whoever has this file can act as your bot. Never put it into a repository. If you lose it, make a new key and delete the old one on the same page.

4. In the left sidebar click **Install App**, then **Install** next to your account. Choose **Only select repositories**, select the ones in your project, and click **Install**.

5. Tell mandor about it in `mandor.yaml`:

   ```yaml
   plugins:
     settings:
       github:
         client_id: Iv23liExample
         credential_ref: file://~/.config/mandor/github-app.pem
   ```

6. Check it. mandor asks GitHub who it is:

   ```console
   $ mandor doctor
   ...
   ok    github: mandor acts as github:octoapp[bot]
   ```

mandor always changes labels as this bot. For [everything else it does on GitHub](issue-to-pull-request.md#choose-who-mandor-is), you can choose somebody else.

### Use a token instead

Without `client_id`, the credential is a token, and GitHub shows its owner as the one who changed something. Make a [fine-grained personal access token](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens#creating-a-fine-grained-personal-access-token) for only the repositories in your project, with the repository permission **Issues**, read and write. Put it into a variable of the shell in which you run mandor, and name the variable:

```yaml
plugins:
  settings:
    github:
      credential_ref: env://MANDOR_GITHUB_TOKEN
```

Keep the prefix `MANDOR_`: mandor never passes such a variable on to an agent.

## Describe the labels

Add them to `mandor.yaml`:

```yaml
resources:
  desired:
    - provider: github
      kind: label
      project: example
      name: ready-dev
      spec:
        color: "1D76DB"
        description: Work item is ready for development
```

| Key | Meaning |
| --- | --- |
| `project` | A project in `mandor.yaml` |
| `repository` | Name of the repository in the project. You can leave it out when the project has only one |
| `name` | The label. Upper and lower case are the same on GitHub |
| `spec.color` | Six hexadecimal digits without `#`. Keep the quotes |
| `spec.description` | At most 100 characters |
| `ownership` | `managed`, or `observed` for a label mandor only reads. Default: `managed` |

mandor only looks after what you write down. Without a `description`, the label can have any.

You can also keep them in files of their own, `.mandor/resources/<any name>.yaml`:

```yaml
version: 1
desired:
  - provider: github
    # ...
```

`mandor resource validate` checks all of them without asking GitHub.

## Make them

1. See what would happen. This changes nothing:

   ```console
   $ mandor resource plan
   no change      example/app github label bug
   needs --adopt  example/app github label needs:plan
       color: "ededed" -> "fbca04"
   create         example/app github label ready-dev
       color: "1d76db"
       description: "Work item is ready for development"
   ```

   `needs --adopt` marks a label that somebody else made, and that looks different. mandor leaves it alone until you run `mandor resource apply --adopt`.

2. Do it. The command shows the same again and asks for confirmation:

   ```console
   $ mandor resource update ready-dev
   create         example/app github label ready-dev
       color: "1d76db"
       description: "Work item is ready for development"
   Make these changes? [y/N]: y
   created  example/app github label ready-dev  run_n5dq7xklgm5v
   ```

`mandor resource apply` does the same for all resources. Every command takes names and `--project` to look at fewer, and `--yes` answers the question for a script. Running it again is always safe: it only does what is still missing.

`mandor audit show <run>` tells who asked for a change, which bot made it, and what it was.

## Notice when somebody changes one

```console
$ mandor resource sync ready-dev
drifted   example/app github label ready-dev
    external ref: 208045948
    last seen: 2026-12-30T06:27:39+00:00
    color: "000000" -> "1d76db"
```

`sync` looks at GitHub and remembers what it found. `mandor resource status` shows that again without asking GitHub. To repair the label, run `mandor resource apply`. If the new color is better, change `mandor.yaml` instead.

| State | Meaning |
| --- | --- |
| `declared` | mandor has never looked for it |
| `in_sync` | It was as described when mandor last looked |
| `drifted` | It was different, archived, or missing |
| `error` | mandor could not read or change it. The reason is shown below it |
| `planned` | mandor is changing it, or was interrupted while it did. `sync` finds out what became of it |
| `orphaned` | It is no longer in `mandor.yaml`. The label is still on GitHub |

## When it does not work

| What you see | What to do |
| --- | --- |
| `ACTOR_NOT_AVAILABLE` | mandor cannot sign in, or the App is not installed on this repository or lacks a permission. The message says which. After you change the permissions of an App, GitHub asks you to accept them where it is installed |
| `RESOURCE_OWNERSHIP_REQUIRED` | Somebody else made the label. Pass `--adopt` to overwrite it, or describe it as it is |
| `RESOURCE_DRIFT_DETECTED` | The label or its description in `mandor.yaml` changed after mandor showed you the plan. Nothing was changed; run the command again |
| `RESOURCE_SPEC_INVALID` | The description has a mistake, or GitHub refuses it |
| `RESOURCE_PROVIDER_UNAVAILABLE` | GitHub cannot be reached, or accepts no more requests until the time in the message |

One failure does not stop the others. The command then ends with status 1, and the next `apply` only does the rest.

## Good to know

- Prompts can [use a label by its key](operations.md#resources-in-a-prompt), so that no agent works with a misspelled one.
- With a [system user for the agents](run-on-a-server.md), `mandor doctor` also makes sure that this user cannot read the key. Without one, you can at least [deny Claude Code access to it](https://code.claude.com/docs/en/sandbox-setup#deny-access-to-your-credentials) in the settings of its profile, for commands and for its Read tool.
- mandor waits a second between two changes, because GitHub asks for that.
- mandor looks at a label again right before it changes it. A change that somebody makes within the few milliseconds after that look is overwritten, because GitHub offers no way to rule this out.
- A `kind: project_field`, for a field of GitHub Projects, can be described already. mandor checks it, and `apply` reports that it cannot make one yet.
