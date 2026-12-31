from mandor.plugins.local_runner.runner import LocalRunner
from mandor.sdk import API_VERSION, Plugin, PluginContext


def _runner(context: PluginContext) -> LocalRunner:
    return LocalRunner(
        context.data_path,
        context.environment,
        run_as=context.run_as,
        worktrees_path=context.worktrees_path,
    )


plugin = Plugin(api_version=API_VERSION, runners={"local": _runner})
