"""FlowStudio 统一契约层。

单一事实源：`app/domain/tech/*.py` 的 Pydantic 模型。
派生产物：`tech/schema/*.schema.json`、`tech/openapi.json`、
`frontend/src/api/generated/contracts.ts`，全部由脚本生成，禁止手改。
"""

from .base import StrictModel, canonical_json, content_hash, sha256_hex
from .change import (
    ChangeType,
    ImpactAnalysis,
    ImpactReason,
    ImpactedTask,
    RequirementChange,
    SpecDiff,
)
from .codes import ERROR_HTTP_STATUS, ErrorCode, IssueCode, RunFailureCode
from .constants import API_PREFIX, PROMPT_VERSION, RULES_VERSION, SCHEMA_VERSION
from .governance import (
    ExecutabilityReport,
    ExecutabilityRisk,
    ExecutabilityRiskKind,
    RiskSeverity,
    StageGate,
    StageGatePolicy,
    StageGateReport,
    StageGateRequest,
    StageGateState,
    StageRoleRule,
)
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
from .spec import DesignSpecContent, Requirement, RequirementKind, RequirementPriority
from .scheduling import (
    CriticalPathReport,
    EdgeDelta,
    EffortSource,
    PlanDiff,
    RedundancyReport,
    RedundantDependency,
    RoleLoad,
    TaskChangeKind,
    TaskDelta,
    TaskSchedule,
)
from .tasks import AssumptionImpact, Task, TaskPriority, TaskProposal
from .validation import Issue, IssueSeverity, TaskEdge, ValidationReport
from .workflow import (
    Layout,
    OriginMode,
    PlanRevision,
    PlanSource,
    Project,
    SpecRevision,
)

__all__ = [
    "API_PREFIX",
    "AssumptionImpact",
    "ChangeType",
    "CriticalPathReport",
    "DesignSpecContent",
    "ERROR_HTTP_STATUS",
    "EdgeDelta",
    "EffortSource",
    "ErrorCode",
    "ExecutabilityReport",
    "ExecutabilityRisk",
    "ExecutabilityRiskKind",
    "Granularity",
    "ImpactAnalysis",
    "ImpactReason",
    "ImpactedTask",
    "Issue",
    "IssueCode",
    "IssueSeverity",
    "Layout",
    "OriginMode",
    "PROMPT_VERSION",
    "PlanDiff",
    "PlanRevision",
    "PlanSource",
    "PlanningConfig",
    "PlanningMode",
    "PlanningPolicy",
    "PlanningRun",
    "PlanningStatus",
    "Project",
    "RULES_VERSION",
    "RedundancyReport",
    "RedundantDependency",
    "Requirement",
    "RequirementChange",
    "RequirementKind",
    "RequirementPriority",
    "RiskSeverity",
    "RoleLoad",
    "RunError",
    "RunFailureCode",
    "SCHEMA_VERSION",
    "SpecDiff",
    "SpecRevision",
    "StageGate",
    "StageGatePolicy",
    "StageGateReport",
    "StageGateRequest",
    "StageGateState",
    "StageRoleRule",
    "StrictModel",
    "Task",
    "TaskChangeKind",
    "TaskDelta",
    "TaskEdge",
    "TaskPriority",
    "TaskProposal",
    "TaskSchedule",
    "TokenUsage",
    "ValidationReport",
    "canonical_json",
    "content_hash",
    "sha256_hex",
]
