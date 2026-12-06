"""FlowStudio 统一契约层。

单一事实源：`app/domain/tech/*.py` 的 Pydantic 模型。
派生产物：`tech/schema/*.schema.json`、`tech/openapi.json`、
`frontend/src/api/generated/contracts.ts`，全部由脚本生成，禁止手改。
"""

from .base import StrictModel, canonical_json, content_hash, sha256_hex
from .codes import ERROR_HTTP_STATUS, ErrorCode, IssueCode, RunFailureCode
from .constants import API_PREFIX, PROMPT_VERSION, RULES_VERSION, SCHEMA_VERSION
from .planning import (
    Granularity,
    PlanningConfig,
    PlanningMode,
    PlanningPolicy,
    PlanningRun,
    PlanningStatus,
    RunError,
    TokenUsage,
)
from .node_registry import (
    NODE_SPECS,
    CapabilityRef,
    CapabilityRegistry,
    NodeRegistryDocument,
    NodeSpec,
    node_spec,
    registry_document,
)
from .spec import DesignSpecContent, Requirement, RequirementKind, RequirementPriority
from .tasks import AssumptionImpact, Task, TaskPriority, TaskProposal
from .validation import Issue, IssueSeverity, TaskEdge, ValidationReport
from .workflow_nodes import (
    ControlEdge,
    DataBinding,
    NodeType,
    ResourceBinding,
    SubflowConfig,
    SubflowNode,
    WorkflowDefinition,
    WorkflowModule,
    WorkflowReadiness,
    WorkflowType,
    WorkflowValidationReport,
)
from .workflow import (
    Layout,
    OriginMode,
    PlanRevision,
    PlanSource,
    Project,
    SpecRevision,
)
from .workflow_plan import PlanEdge, PlanNode, WorkflowPlanDraft

__all__ = [
    "API_PREFIX",
    "AssumptionImpact",
    "CapabilityRef",
    "CapabilityRegistry",
    "ControlEdge",
    "DataBinding",
    "DesignSpecContent",
    "ERROR_HTTP_STATUS",
    "ErrorCode",
    "Granularity",
    "Issue",
    "IssueCode",
    "IssueSeverity",
    "Layout",
    "NODE_SPECS",
    "NodeRegistryDocument",
    "NodeSpec",
    "NodeType",
    "OriginMode",
    "PROMPT_VERSION",
    "PlanRevision",
    "PlanSource",
    "PlanningConfig",
    "PlanningMode",
    "PlanningPolicy",
    "PlanningRun",
    "PlanningStatus",
    "PlanEdge",
    "PlanNode",
    "Project",
    "RULES_VERSION",
    "Requirement",
    "RequirementKind",
    "RequirementPriority",
    "ResourceBinding",
    "RunError",
    "RunFailureCode",
    "SCHEMA_VERSION",
    "SpecRevision",
    "StrictModel",
    "SubflowConfig",
    "SubflowNode",
    "Task",
    "TaskEdge",
    "TaskPriority",
    "TaskProposal",
    "TokenUsage",
    "ValidationReport",
    "WorkflowDefinition",
    "WorkflowModule",
    "WorkflowPlanDraft",
    "WorkflowReadiness",
    "WorkflowType",
    "WorkflowValidationReport",
    "canonical_json",
    "content_hash",
    "node_spec",
    "registry_document",
    "sha256_hex",
]
