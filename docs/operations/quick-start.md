# Quick start

At the end of this page an agent has done a small task in one of your repositories, and its work is a branch there.

You need:

- git, with your name and email address set, and a clone of a repository whose `origin` you can push to
- [uv](https://docs.astral.sh/uv/getting-started/installation/)
- [Claude Code](https://code.claude.com/docs/en/setup), installed and signed in. On Linux its sandbox also needs two packages: `sudo apt-get install bubblewrap socat`

To use Codex instead, write `codex` wherever this page says `claude` or `claude-code`. It needs no packages.

## Set up mandor

1. Install the `mandor` command:

   ```sh
   uv tool install git+https://github.com/upiksaleh/mandor
   ```

2. Make a folder for the configuration and the data, outside every repository, and fill it with examples:

   ```sh
   mkdir ~/mandor
   cd ~/mandor
   mandor init
   ```

3. Describe your repository at the end of `mandor.yaml`. Replace `owner/app` with its name on GitHub, `/home/ada/app` with the folder of your clone, and `main` if its default branch has another name:

   ```yaml
   projects:
     example:
       repositories:
         app:
           provider: github
           external_ref: owner/app
           role: public
           default_branch: main
           working_directory: /home/ada/app
       agents:
         claude:
           role: developer
   ```

4. Create the database and register the agent. You do not need the token this prints:

   ```sh
   mandor db migrate
   mandor agent register claude --client claude-code
   ```

5. Check everything:

   ```sh
   mandor doctor
   ```

   A line that starts with `fail` says what to correct. Warnings about `codex`, Spec Kit, the worker, and approvals can wait.

## Give the agent a task

1. Open a second terminal, start the worker there, and leave it running. It starts the agents:

   ```sh
   cd ~/mandor
   mandor worker run
   ```

2. Back in the first terminal, write down a task and start the workflow `implement` with it:

   ```sh
   echo "Add a file hello.txt that says hello." > task.md
   mandor workflow run implement --project example --input-file task=task.md
   ```

   This prints the ID of the operation, such as `op_apzycrhcmlff`. Use yours in the next steps.

3. Repeat this until the state is `succeeded`, which should take less than a minute:

   ```sh
   mandor operation status op_apzycrhcmlff
   ```

   If it is `failed`, the parts `error` and `last output` tell why. Correct that, then continue with `mandor operation resume op_apzycrhcmlff`.

4. Read what the agent did. It worked in a folder of its own, so your clone has not changed:

   ```sh
   cat var/worktrees/op_apzycrhcmlff/hello.txt
   ```

5. Publish it. mandor makes the commit in your name and pushes it to `origin`:

   ```sh
   mandor operation publish op_apzycrhcmlff --message "Say hello"
   ```

## Check the result

```console
$ git -C /home/ada/app ls-remote origin 'mandor/*'
7b6385edb6a392b685de9ad92d14a9f093ec612b	refs/heads/mandor/op_apzycrhcmlff
```

The work is on this branch, and nowhere else. Merge it like any other, for example with a pull request.

## What next

- [Run an agent](first-run.md) explains what you just did: what an agent may do on your computer, how to stop or continue it, and what happens when you publish. Read it before you hand over real work.
- [Let several agents work on a task](multi-step-workflows.md), for example one that writes and one that reviews.
- [Start work with a label on GitHub](github-labels.md).
- [Let an agent ask mandor](connect-an-agent.md) what became of an operation.
- [Run mandor on a server](run-on-a-server.md), so that it works while your computer is off.
