"""Everything a plugin may use. Any other module of mandor can change without notice."""

from mandor.sdk.check import CheckResult, CheckStatus
from mandor.sdk.errors import ErrorCode, MandorError
from mandor.sdk.event_source import EventSource, IncomingEvent, WorkItemContent
from mandor.sdk.plugin import API_VERSION, Plugin, PluginContext
from mandor.sdk.publisher import Published, Publisher
from mandor.sdk.repository import RepositorySpec
from mandor.sdk.resource_provider import (
    AppliedResource,
    ApplyResourceRequest,
    FieldChange,
    KindCapabilities,
    ObservedResource,
    ObserveResourceRequest,
    PlanAction,
    PlanResourceRequest,
    ResourceCapabilities,
    ResourcePlan,
    ResourceProvider,
)
from mandor.sdk.runner import (
    Changes,
    Halted,
    OnStart,
    Probe,
    ProcessIdentity,
    Runner,
    RunReport,
    RunRequest,
    Worktree,
)
from mandor.sdk.secret import Secret
from mandor.sdk.workflow_engine import (
    EngineJob,
    EngineWorkflow,
    Gate,
    StepOutput,
    WorkflowEngine,
    WorkflowStep,
)
from mandor.sdk.yaml_mapping import parse_mapping

__all__ = [
    "API_VERSION",
    "AppliedResource",
    "ApplyResourceRequest",
    "Changes",
    "CheckResult",
    "CheckStatus",
    "EngineJob",
    "EngineWorkflow",
    "ErrorCode",
    "EventSource",
    "FieldChange",
    "Gate",
    "Halted",
    "IncomingEvent",
    "KindCapabilities",
    "MandorError",
    "ObserveResourceRequest",
    "ObservedResource",
    "OnStart",
    "PlanAction",
    "PlanResourceRequest",
    "Plugin",
    "PluginContext",
    "Probe",
    "ProcessIdentity",
    "Published",
    "Publisher",
    "RepositorySpec",
    "ResourceCapabilities",
    "ResourcePlan",
    "ResourceProvider",
    "RunReport",
    "RunRequest",
    "Runner",
    "Secret",
    "StepOutput",
    "WorkItemContent",
    "WorkflowEngine",
    "WorkflowStep",
    "Worktree",
    "parse_mapping",
]
