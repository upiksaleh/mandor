# Write a plugin

At the end of this guide mandor runs a workflow engine of your own. The finished example is in [`echo/`](echo/): its engine writes the prompt to a file, and its resource provider keeps notes in files.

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
   | `resource_providers` | `ResourceProvider` | `provider` under `resources` in `mandor.yaml` |
   | `code_hosts` | `CodeHost` | `provider` of a repository in `mandor.yaml` |
   | `agent_clients` | `AgentClient` | `client` in `.mandor/agent-profiles/*.yaml` with version 2 |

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

5. Use the engine in a workflow, for example a copy of `implement`. Start it like [any other](../operations/first-run.md), with a worker running:

   ```sh
   sed 's/^engine: .*/engine: echo/' .mandor/workflow-rules/implement.yaml > .mandor/workflow-rules/echo.yaml
   mandor workflow run echo --project example --input task=hello
   ```

   The prompt is then in `ECHO.md` in the worktree.

## Check the result

```console
$ mandor plugin list
builtin (mandor 0.1.0): workflow engine builtin, agent client command
claude_code (mandor 0.1.0): agent client claude-code
codex (mandor 0.1.0): agent client codex
github (mandor 0.1.0): event source github, resource provider github, code host github
local_runner (mandor 0.1.0): runner local
push_branch (mandor 0.1.0): publisher push_branch
speckit (mandor 0.1.0): workflow engine speckit
echo (mandor-echo 0.1.0): workflow engine echo, resource provider echo
```

mandor ships its types, so a type checker finds a method that is missing or wrong: `mypy --strict src`.

## Settings and secrets

What `mandor.yaml` has under `plugins.settings.<name of the plugin>` arrives as `PluginContext.settings`:

```yaml
plugins:
  enabled: [echo]
  settings:
    echo:
      folder: notes
```

mandor does not know what your settings mean, so check them when your class is created. For a mistake, raise `CONFIG_INVALID` and name the key, but never the value: somebody may have put a secret there. The environment cannot change these settings.

A setting never holds a secret, only where it is: `env://NAME` or `file://<path>`. Call `PluginContext.secret(ref)` at the moment you need it, so that all other commands work without it. You get a `Secret`, which no log or error shows. Pass `reveal()` to the library that needs the value, and to nothing else. When agents run as a user of their own, `mandor doctor` checks that this user can read no file you name this way.

## Provide a resource

A `ResourceProvider` lets mandor keep something at a vendor the way it is declared. [`notes.py`](echo/src/mandor_echo/notes.py) is a small one. It only translates:

| Method | What it does |
| --- | --- |
| `check` | Tells `mandor doctor` whether the vendor accepts mandor, and as whom |
| `actor` | Names who the vendor sees, for the audit log |
| `capabilities` | Lists the kinds of resources, whether each repository has its own, and whether mandor can change them yet |
| `observe` | Reads one resource. A missing one is an answer, not an error |
| `plan` | Compares a declaration with what was read, without the network. mandor also uses it to check a declaration |
| `apply` | Sends the changes of a plan, as one change |

mandor decides everything else: who owns a resource, when to ask for confirmation, in which order things happen, and what is written to the audit log. `tests/contract/test_resource_providers.py` holds what it expects of every provider. Add a case for yours to run it.

## Let steps ask another agent

An `AgentClient` lets [`mandor agent run`](../operations/multi-step-workflows.md#ask-an-agent-in-a-step) work with one more kind of agent. An agent that needs neither sessions nor a count of its tokens can do without one: `client: command` runs any program.

| Method | What it does |
| --- | --- |
| `remembers` | Whether the agent can go on with an earlier session. If not, a profile with `session` is refused |
| `check` | Refuses settings of a profile that the agent has no use for |
| `command` | Builds the command for one turn. The prompt arrives on standard input |
| `session_in` | Finds the name of the session in a line of the output, while the agent still works. So the work can go on even after somebody stopped the agent halfway |
| `read` | Finds the answer and the tokens in the whole output, or raises what the agent says about a failure |

mandor runs the command in the worktree of the operation, with the environment and the time limit of the profile. It checks the form of the answer, asks again when that is wrong, and decides which session to go on with.

## Good to know

- Raise `MandorError` with a code from `ErrorCode` for a failure the user should see. The message ends up in `mandor operation status`.
- Suggest variables that start with `MANDOR_` for secrets in the environment: mandor never passes such a variable on to an agent.
- Read and write files in a worktree with commands, through `Worktree.run` and `Worktree.capture`. The folder can belong to a system user whose files mandor cannot open.
- Run git through `Worktree.git`, never yourself. An agent can change the `.git` file of its worktree and make git run a program of its choice.
- mandor refuses to start with a plugin that cannot be loaded, that was made for another API version, or that uses a name which is already taken.
