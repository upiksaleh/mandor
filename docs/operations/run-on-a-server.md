# Run mandor on a server

At the end of this guide mandor runs on a Linux server, its agents work as a system user of their own, and a label on GitHub can start them.

You need a server with systemd and `sudo`, such as Ubuntu 26.04, an account there that may use `sudo`, and a domain name that points to the server. On that server, [install mandor](install.md) first, with your configuration in `/srv/mandor`. In the examples your account is `ada`.

## What a user of their own changes

Without it, agents run as you. Their sandbox keeps them from approving their own work, but not from reading most of your files, credentials included. With it, the system keeps them from:

- opening the database, so they cannot approve anything
- reading your git credentials, or changing your clones
- acting as [your bot on GitHub](manage-labels.md), as long as only you can read its key
- stopping or changing mandor

It does not keep them from the network, from what every user of the server can read, or from the accounts they are signed in to. All agents share this user, so one can also reach the work of another, and its token for mandor if it has one. That is why the sandbox options in the agent profiles are still worth keeping.

Two things no longer work then, because the steps of a workflow have no access to mandor either: they cannot [act on GitHub](issue-to-pull-request.md#before-you-start), nor [ask an agent](multi-step-workflows.md#ask-an-agent-in-a-step) with `mandor agent run`. So the examples `issue-to-pr` and `revise-pr` need agents that run as you. You can still publish what the agents did, and open the pull request yourself.

Your clones stay yours. mandor gives the agents a repository of their own in `/home/mandor-agent/mandor/`, and takes the result back only when you publish it. So this user needs no access to GitHub, also for a private repository.

## Give the agents a user

1. Create the user, and allow yourself to run commands as this user, and only as this one:

   ```sh
   sudo useradd --create-home --shell /bin/bash mandor-agent
   echo "$USER ALL=(mandor-agent) NOPASSWD:SETENV: ALL" | sudo tee /etc/sudoers.d/mandor
   sudo chmod 0440 /etc/sudoers.d/mandor
   sudo visudo --check
   ```

2. Become that user, install the commands of your agents, and sign in to them. Workflows with several steps also need `specify` here. mandor finds everything in `~/.local/bin`:

   ```sh
   sudo -iu mandor-agent
   ```

   The sandbox of Claude Code also needs the packages `bubblewrap` and `socat`, and Ubuntu 26.04 blocks it even then. [Check the sandbox](first-run.md#steps) as this user, because an operation whose agent cannot run any command still ends as `succeeded`.

3. Name the user in `/srv/mandor/mandor.yaml`. Only this file can set it, not the environment:

   ```yaml
   runner:
     run_as: mandor-agent
   ```

4. Check it from `/srv/mandor`:

   ```console
   $ mandor doctor
   ...
   ok    agent profile claude: /home/mandor-agent/.local/bin/claude
   ...
   ok    runner: agents run as mandor-agent
   ok    approvals: mandor-agent cannot open the database
   ```

## Run mandor as a service

The simplest setup uses a user-level systemd service. Run this as the account that owns the
database, without `sudo`:

```sh
mandor service install
systemctl --user daemon-reload
systemctl --user enable --now mandor
loginctl enable-linger "$USER"  # keep it running after logout
```

This starts `mandor up`, which supervises both the server and worker. Use `mandor status` when
the server is unavailable. On a machine without systemd, run `mandor up` under another process
supervisor.

For a system-wide setup, or when separate units are preferred, use the units below.

1. Store the secret of the webhook where only the system can read it:

   ```sh
   sudo install -D -m 0600 /dev/null /etc/mandor/server.env
   echo "MANDOR_GITHUB_WEBHOOK_SECRET=$(openssl rand -hex 32)" | sudo tee /etc/mandor/server.env
   ```

2. Write `/etc/systemd/system/mandor-server.service`:

   ```ini
   [Unit]
   Description=mandor server
   Wants=network-online.target
   After=network-online.target

   [Service]
   User=ada
   WorkingDirectory=/srv/mandor
   ExecStart=/home/ada/.local/bin/mandor server run
   EnvironmentFile=/etc/mandor/server.env
   Restart=on-failure

   [Install]
   WantedBy=multi-user.target
   ```

   And `/etc/systemd/system/mandor-worker.service`:

   ```ini
   [Unit]
   Description=mandor worker
   Wants=network-online.target
   After=network-online.target

   [Service]
   User=ada
   WorkingDirectory=/srv/mandor
   ExecStart=/home/ada/.local/bin/mandor worker run
   # The worker stops its agent by itself, so that the operation can be resumed.
   KillMode=mixed
   Restart=on-failure

   [Install]
   WantedBy=multi-user.target
   ```

   Do not add `NoNewPrivileges` to either of them, because it blocks `sudo`. The server needs it to show an agent the result of an operation.

3. Start both, now and after every restart of the server:

   ```sh
   sudo systemctl daemon-reload
   sudo systemctl enable --now mandor-server mandor-worker
   ```

The worker fetches from GitHub without you, so your credentials must work without a question. `git -C <clone> fetch` in a new shell shows whether they do.

## Let GitHub in

Skip this if mandor [asks GitHub](github-labels.md) what happened there. Then nobody outside has to reach the server.

For webhooks, keep mandor on the loopback interface and forward only `/webhooks/` through HTTPS. Local agent tokens belong on that server or in an SSH tunnel. If you also need [remote MCP with GitHub OAuth](connect-an-agent.md#connect-a-remote-agent), use its separate route list. The following `Caddyfile` configures webhooks and lets [Caddy](https://caddyserver.com/docs/) manage the certificate.

```text
mandor.example.com {
	handle /webhooks/* {
		reverse_proxy 127.0.0.1:8000
	}
	handle {
		respond 404
	}
}
```

Then [add the trigger](github-labels.md) and [the webhook](github-labels.md#let-github-send-webhooks), with the address `https://mandor.example.com/webhooks/github` and the secret from `/etc/mandor/server.env`.

## Check the result

```sh
systemctl status mandor-server mandor-worker
journalctl --unit mandor-worker --follow
```

`mandor doctor` reports a worker that runs and a server that answers. When you add the label to an issue, `mandor event list` shows the operation it started.

## Look at the work

The worktrees belong to `mandor-agent`, so look at them as that user. `mandor operation status <operation>` prints the path:

```sh
sudo -u mandor-agent git -C <worktree> diff
```

You [publish](first-run.md#publish-the-result) as before: `mandor-agent` makes the commit, with your name and email address, and mandor pushes it from your clone, with your credentials. Only the `pre-push` hook of your clone runs for that. It sees the files of your clone, not those of the worktree.

They are in `/home/mandor-agent/mandor/worktrees/`, whatever `folder` says under `runner.worktrees`. [`mandor worktree`](first-run.md#check-the-result) lists and removes them as usual.

## Good to know

- To update mandor, run `uv tool upgrade mandor`, `mandor db migrate`, and `sudo systemctl restart mandor-server mandor-worker`. An operation that is interrupted by this can be resumed.
- Finish your operations before you change `run_as`. Their worktrees stay where they are, so they can no longer be resumed or published.
- The [`setup`](first-run.md#prepare-the-worktree) of a repository runs as `mandor-agent` too. Hooks for its commits have to be installed by that command.
- The repository of the agents has no `origin`. Files in Git LFS and private submodules cannot be loaded there.
- `sudo` writes every command to the system log. For a workflow with several steps that includes the prompt.
