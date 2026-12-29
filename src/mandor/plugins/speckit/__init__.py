from mandor.plugins.speckit.engine import SpecKitWorkflowEngine
from mandor.sdk import API_VERSION, Plugin

plugin = Plugin(api_version=API_VERSION, workflow_engines={"speckit": SpecKitWorkflowEngine})
