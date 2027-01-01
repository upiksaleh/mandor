# Install mandor

At the end of this guide mandor knows your project and `mandor doctor` reports no problem. If you are new to mandor, take the [quick start](quick-start.md) instead: it goes on until an agent has done its first task.

You need [uv](https://docs.astral.sh/uv/), git, and a clone of each repository your agents will work on. Workflows with several steps also need [Spec Kit](multi-step-workflows.md).

## Steps

1. Install the `mandor` command. `uv tool upgrade mandor` updates it later.

   ```sh
   uv tool install git+https://github.com/upiksaleh/mandor
   ```

2. In the folder that will hold the configuration and the data, create `mandor.yaml` and an example workflow in `.mandor/`:

   ```sh
   mandor init
   ```

3. Fill in your project at the end of `mandor.yaml`, then check everything:

   ```sh
   mandor config validate
   ```

4. Create the database:

   ```console
   $ mandor db migrate
   revision before: none
   revision after: 0025
   ```

   Run it again after every update of mandor. When there is nothing to do, it changes nothing.

## Check the result

```sh
mandor doctor
mandor project show <project>
```

`doctor` prints `ok`, `warn`, or `fail` for each check, says how to fix what is wrong, and exits with status 1 when something failed. It never changes anything.

Next, [run an agent](first-run.md). After that, [turn an issue into a pull request](issue-to-pull-request.md).

## Configuration

- mandor reads the file given with `--config`, else the one named in `MANDOR_CONFIG`, else `mandor.yaml` in the current folder.
- Relative paths in the file start at the folder of the file.
- An environment variable can override a deployment setting. For example, `MANDOR_SERVER__PORT` replaces `port` under `server`. Only the file can set `server.remote_mcp`, `projects`, `plugins`, `runner`, `worker`, and `resources` because they decide what agents, plugins, and mandor itself may do.
- A project or repository you remove from the file becomes inactive. Its history stays, but its agents lose their roles.
- Never put a token or another secret in the file. Where mandor needs one, the file [names its place](manage-labels.md#give-mandor-a-bot).

Logs are kept in the folder of the database, and so are worktrees, unless you [choose another folder](issue-to-pull-request.md#one-worktree-for-everything). The database and the logs are readable only by the user who created them. Run every mandor command as that user. The worktrees belong to the agents instead when they [run as a user of their own](run-on-a-server.md).
