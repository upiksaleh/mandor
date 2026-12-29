# Write a plugin

At the end of this guide mandor runs a workflow engine of your own. The finished example is in [`echo/`](echo/): it writes the prompt to a file, and nothing else.

A plugin runs inside mandor, with every right mandor has. There is no sandbox, so install only plugins you trust.

The plugin API has version 0. Any release of mandor may change it.

## Steps

1. Create a package that depends on `mandor` and registers one object in the entry point group `mandor.plugins`:

   ```toml
   [project]
   name = "mandor-echo"
   version = "0.1.0"
   requires-python = ">=3.12"
   dependencies = ["mandor"]

   [project.entry-points."mandor.plugins"]
   echo = "mandor_echo:plugin"
   ```

2. In the module, write a class that fulfils a contract from `mandor.sdk`, and name it in a `Plugin`:

   ```python
   plugin = Plugin(api_version=API_VERSION, workflow_engines={"echo": EchoEngine})
   ```

   | Field | Contract | Where its name is used |
   | --- | --- | --- |
   | `workflow_engines` | `WorkflowEngine` | `engine` in `.mandor/workflow-rules/*.yaml` |
   | `runners` | `Runner` | not selectable yet; mandor always uses `local` |
   | `publishers` | `Publisher` | not selectable yet; mandor always uses `push_branch` |
   | `event_sources` | `EventSource` | `provider` of a repository in `mandor.yaml`, and the address `/webhooks/<name>` |

   mandor calls the class with a `PluginContext`. Import from `mandor.sdk` only: every other module can change without notice.

3. Install the package next to mandor:

   ```sh
   uv tool install git+https://github.com/upiksaleh/mandor --with <path to your package>
   ```

4. Name the plugin in `mandor.yaml`. Until then it is not even imported:

   ```yaml
   plugins:
     enabled: [echo]
   ```

## Check the result

```console
$ mandor plugin list
builtin (mandor 0.1.0): workflow engine builtin
github (mandor 0.1.0): event source github
local_runner (mandor 0.1.0): runner local
push_branch (mandor 0.1.0): publisher push_branch
speckit (mandor 0.1.0): workflow engine speckit
echo (mandor-echo 0.1.0): workflow engine echo
```

mandor ships its types, so a type checker finds a method that is missing or wrong: `mypy --strict src`.

## Good to know

- Raise `MandorError` with a code from `ErrorCode` for a failure the user should see. The message ends up in `mandor operation status`.
- Read a secret from `PluginContext.environment`, under a name that starts with `MANDOR_`: mandor never passes such a variable on to an agent.
- Read and write files in a worktree with commands, through `Worktree.run` and `Worktree.capture`. The folder can belong to a system user whose files mandor cannot open.
- Run git through `Worktree.git`, never yourself. An agent can change the `.git` file of its worktree and make git run a program of its choice.
- mandor refuses to start with a plugin that cannot be loaded, that was made for another API version, or that uses a name which is already taken.
