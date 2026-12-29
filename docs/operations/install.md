# Install mandor

At the end of this guide mandor knows your project and `mandor doctor` reports no problem.

You need [uv](https://docs.astral.sh/uv/), git, and a clone of each repository your agents will work on. Workflows with several steps also need [Spec Kit](multi-step-workflows.md).

## Steps

1. Install the `mandor` command from a clone. The clone has to stay where it is, because the database migrations are read from it.

   ```sh
   uv tool install --editable <path to the mandor clone>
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
   revision after: 0009
   ```

   Run it again after every update of mandor. When there is nothing to do, it changes nothing.

## Check the result

```sh
mandor doctor
mandor project show <project>
```

`doctor` prints `ok`, `warn`, or `fail` for each check, says how to fix what is wrong, and exits with status 1 when something failed. It never changes anything.

Next, [run an agent](first-run.md).

## Configuration

- mandor reads the file given with `--config`, else the one named in `MANDOR_CONFIG`, else `mandor.yaml` in the current folder.
- Relative paths in the file start at the folder of the file.
- An environment variable overrides a setting: `MANDOR_SERVER__PORT` replaces `port` under `server`. The `projects` section can only be changed in the file, because it gives agents their roles.
- A project or repository you remove from the file becomes inactive. Its history stays, but its agents lose their roles.
- Never put a token or another secret in the file.

Worktrees and logs are kept in the folder of the database. The database and the logs are readable only by the user who created them. Run every mandor command as that user.
