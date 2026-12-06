"""HTTP 接口契约：请求/响应 DTO、错误体、分页与 operation 表。

operation 表是 OpenAPI 的唯一定义来源；FastAPI 路由实现后由契约漂移测试比对，
避免"文档一套、路由一套"。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Any, Literal, Union

from pydantic import Field, model_validator

from .base import (
    BodyText,
    Identifier,
    LayoutKey,
    PatchScope,
    Sha256Hex,
    ShortText,
    StrictModel,
    UtcTimestamp,
    Uuid,
    enum_value,
    text,
)
from .codes import ErrorCode
from .constants import (
    API_PREFIX,
    MAX_ISSUE_REFS,
    MAX_PLAN_REVISION_NAME,
    MAX_TASKS,
    PAGE_SIZE_MAX,
)
from .node_registry import NodeRegistryDocument
from .planning import PlanningConfig, PlanningMode, PlanningPolicy, PlanningRun, PlanningRunCreated
from .spec import DesignSpecContent
from .tasks import Task
from .validation import Issue, ValidationReport
from .workflow import (
    CanvasNote,
    ExportBundle,
    Layout,
    PlanDerivation,
    PlanRevision,
    PlanRevisionSummary,
    Position,
    Project,
    SpecRevision,
    Viewport,
)
from .workflow_nodes import (
    ControlEdge,
    DataBinding,
    ResourceBinding,
    NodeType,
    WorkflowDefinition,
    WorkflowModule,
    WorkflowNode,
    WorkflowType,
    WorkflowValidationReport,
)
from .workflow_plan import WorkflowPlanDraft, WorkflowPlanMode


class CreateProjectRequest(StrictModel):
    name: text(1, 120)


class SpecRevisionWriteRequest(StrictModel):
    """expected_revision 即 CAS 期望值：初次保存为 0，冲突返回 409。"""

    expected_revision: Annotated[int, Field(ge=0)]
    content: DesignSpecContent


class SpecValidationRequest(StrictModel):
    content: DesignSpecContent


class CreatePlanningRunRequest(StrictModel):
    spec_revision_id: Uuid
    mode: enum_value(PlanningMode)
    config: PlanningConfig
    fixture_id: Identifier | None = None

    @model_validator(mode="after")
    def _mode_matches_fixture(self) -> CreatePlanningRunRequest:
        if self.mode is PlanningMode.TEST and self.fixture_id is None:
            raise ValueError("TEST 模式必须指定 fixture_id")
        if self.mode is PlanningMode.REAL and self.fixture_id is not None:
            raise ValueError("REAL 模式禁止 fixture_id")
        return self


class OrchestrationRequest(StrictModel):
    spec_revision_id: Uuid
    policy: PlanningPolicy | None = None
    tasks: Annotated[list[Task], Field(min_length=1)]


class WorkflowValidationRequest(OrchestrationRequest):
    """与编排请求同形状：复用同一 build，不复制规则。"""


class SavePlanRequest(StrictModel):
    """保存计划只提交任务与来源；派生字段与 source 由服务端推导。"""

    spec_revision_id: Uuid
    name: text(1, MAX_PLAN_REVISION_NAME) | None = None
    planning_run_id: Uuid | None = None
    policy: PlanningPolicy | None = None
    tasks: Annotated[list[Task], Field(min_length=1)]
    confirmed_assumption_ids: list[Identifier]
    layout: Layout | None = None


class SavePlanRevisionRequest(SavePlanRequest):
    expected_revision: Annotated[int, Field(ge=1)]
    parent_revision_id: Uuid | None = None


class LayoutWriteRequest(StrictModel):
    expected_revision: Annotated[int, Field(ge=0)]
    positions: dict[Identifier, Position]
    notes: Annotated[list[CanvasNote], Field(max_length=200)]
    viewport: Viewport


class SavePlanResponse(StrictModel):
    plan_id: Uuid
    revision: PlanRevision


class CreateWorkflowDraftRequest(StrictModel):
    """从已保存的计划版本生成工作流草稿；阈值决定平铺还是按阶段折叠。

    `workflow_type` 决定草稿的执行语义：`software_development` 是构建期主线，
    `application_runtime` 是 Agent 应用的运行视图。类型必须显式给出，不按规格文本推断；
    同一计划版本可以为两种类型各生成一份草稿。
    """

    plan_revision_id: Uuid
    name: text(1, MAX_PLAN_REVISION_NAME) | None = None
    workflow_type: enum_value(WorkflowType) = WorkflowType.SOFTWARE_DEVELOPMENT
    max_inline_tasks: Annotated[int, Field(ge=1, le=MAX_TASKS)] = 8
    max_module_tasks: Annotated[int, Field(ge=1, le=MAX_TASKS)] = 12


class WorkflowDraftWriteRequest(StrictModel):
    """保存草稿：expected_revision 即 CAS 期望值，校验失败不占用版本号。"""

    expected_revision: Annotated[int, Field(ge=1)]
    definition: WorkflowDefinition


class FreezeWorkflowRequest(StrictModel):
    expected_revision: Annotated[int, Field(ge=1)]
    name: text(1, MAX_PLAN_REVISION_NAME) | None = None


class WorkflowDefinitionValidationRequest(StrictModel):
    definition: WorkflowDefinition
    requirement_ids: Annotated[list[Identifier], Field(max_length=MAX_ISSUE_REFS)] = Field(
        default_factory=list
    )


class PreviewWorkflowPlanRequest(StrictModel):
    """把 planner 草案展开成定义；计划版本可选，但含 task 节点时必须提供。"""

    plan_revision_id: Uuid | None = None
    workflow_type: enum_value(WorkflowType) = WorkflowType.SOFTWARE_DEVELOPMENT
    draft: WorkflowPlanDraft


class CreateWorkflowPlanRequest(StrictModel):
    """生成草案：deterministic 不调模型；test 读取 fixture；real 调已配置模型。

    `previous_draft` 与 `feedback` 一起构成 modify：把上一版草案与人工反馈交给真实模型
    重生成，只有 real 模式能兑现反馈，其余模式明确拒绝而不是静默忽略。
    """

    plan_revision_id: Uuid
    mode: enum_value(WorkflowPlanMode) = WorkflowPlanMode.DETERMINISTIC
    fixture_id: Identifier | None = None
    instruction: BodyText | None = None
    previous_draft: WorkflowPlanDraft | None = None
    feedback: BodyText | None = None
    workflow_type: enum_value(WorkflowType) = WorkflowType.SOFTWARE_DEVELOPMENT
    max_inline_tasks: Annotated[int, Field(ge=1, le=MAX_TASKS)] = 8
    max_module_tasks: Annotated[int, Field(ge=1, le=MAX_TASKS)] = 12

    @model_validator(mode="after")
    def _feedback_needs_previous(self) -> "CreateWorkflowPlanRequest":
        if self.feedback is not None and self.previous_draft is None:
            raise ValueError("按反馈重生成需要同时提供上一版草案")
        return self


class ApplyWorkflowPlanRequest(StrictModel):
    """把通过校验的草案落为草稿；草案身份由服务端重算，客户端不能指定 workflow_id。"""

    plan_revision_id: Uuid
    draft: WorkflowPlanDraft
    name: text(1, MAX_PLAN_REVISION_NAME) | None = None
    workflow_type: enum_value(WorkflowType) = WorkflowType.SOFTWARE_DEVELOPMENT


class WorkflowPlanPreview(StrictModel):
    """草案展开结果：定义与校验报告都由服务端现算，不落库、不占用版本号。"""

    draft: WorkflowPlanDraft
    definition: WorkflowDefinition
    validation_report: WorkflowValidationReport


class WorkflowDraft(StrictModel):
    """可编辑草稿：definition 与最新校验报告一起返回，前端据此渲染与提示。"""

    id: Uuid
    project_id: Uuid
    revision: Annotated[int, Field(ge=1)]
    workflow_type: enum_value(WorkflowType)
    spec_revision_id: Uuid | None = None
    plan_revision_id: Uuid | None = None
    name: ShortText | None = None
    definition: WorkflowDefinition
    validation_report: WorkflowValidationReport
    input_hash: Sha256Hex
    created_at: UtcTimestamp
    updated_at: UtcTimestamp


class WorkflowDraftSummary(StrictModel):
    """草稿列表项：只带打开所需的身份与来源，不携带定义与校验报告。"""

    id: Uuid
    project_id: Uuid
    revision: Annotated[int, Field(ge=1)]
    workflow_type: enum_value(WorkflowType)
    spec_revision_id: Uuid | None = None
    plan_revision_id: Uuid | None = None
    name: ShortText | None = None
    created_at: UtcTimestamp
    updated_at: UtcTimestamp


class WorkflowDraftPage(StrictModel):
    items: list[WorkflowDraftSummary]
    next_cursor: text(1, 200) | None


class WorkflowLayout(StrictModel):
    """工作流画布布局（P3）：独立于定义与版本，只存坐标与视口。

    与计划布局同构：`revision` 只用于布局自身的 CAS，拖动节点不会让工作流
    业务版本递增，也不会进入 `input_hash` 或冻结版本。
    """

    workflow_id: Uuid
    revision: Annotated[int, Field(ge=0)]
    positions: dict[LayoutKey, Position]
    viewport: Viewport


class WorkflowLayoutWriteRequest(StrictModel):
    """保存工作流布局；`expected_revision` 过期返回 409，不静默覆盖他人画布。"""

    expected_revision: Annotated[int, Field(ge=0)]
    positions: dict[LayoutKey, Position]
    viewport: Viewport


class PatchLockedField(StrictModel):
    """本次 patch 内受保护的字段：`name` 或 `config.<key>`。"""

    scope: PatchScope
    node_id: Identifier
    field: ShortText


class AddNodeOperation(StrictModel):
    op: Literal["add_node"] = "add_node"
    scope: PatchScope
    node: WorkflowNode


class UpdateNodeOperation(StrictModel):
    """只允许名称与配置；node_id/type 不在请求里，无法被覆盖。"""

    op: Literal["update_node"] = "update_node"
    scope: PatchScope
    node_id: Identifier
    name: ShortText | None = None
    config: dict[str, Any] | None = None


class RenameNodeOperation(StrictModel):
    op: Literal["rename_node"] = "rename_node"
    scope: PatchScope
    node_id: Identifier
    name: ShortText


class RemoveNodeOperation(StrictModel):
    """必须显式列出该节点的全部控制边与绑定，避免静默破坏引用。"""

    op: Literal["remove_node"] = "remove_node"
    scope: PatchScope
    node_id: Identifier
    edges: Annotated[list[ControlEdge], Field(max_length=64)] = Field(default_factory=list)
    bindings: Annotated[list[Identifier], Field(max_length=64)] = Field(default_factory=list)


class ConnectOperation(StrictModel):
    op: Literal["connect"] = "connect"
    scope: PatchScope
    edge: ControlEdge


class DisconnectOperation(StrictModel):
    op: Literal["disconnect"] = "disconnect"
    scope: PatchScope
    edge: ControlEdge


class BindOperation(StrictModel):
    op: Literal["bind"] = "bind"
    scope: PatchScope
    binding: DataBinding | ResourceBinding


class UnbindOperation(StrictModel):
    op: Literal["unbind"] = "unbind"
    scope: PatchScope
    binding_kind: Literal["data", "resource"]
    binding_id: Identifier


class ReplaceNodeOperation(StrictModel):
    """更换节点类型：保留 node_id 与名称，端口按注册表重置，连线与绑定不变。

    改类型后端口可能不再匹配既有连线，由重放后的全量校验给出明确缺陷。
    """

    op: Literal["replace_node"] = "replace_node"
    scope: PatchScope
    node_id: Identifier
    node_type: enum_value(NodeType)
    config: dict[str, Any] | None = None


class ExpandNodeOperation(StrictModel):
    """把一个节点展开成模块子工作流：原节点变成 `subflow`，主画布连线保持不变。

    `module.nodes/edges` 是模块内部图（含模块自己的 start/end）；原节点的
    node_id 保留为 subflow 节点，`module_id` 必须是新 id。
    """

    op: Literal["expand_node"] = "expand_node"
    scope: PatchScope
    node_id: Identifier
    module: WorkflowModule


WorkflowPatchOperation = Annotated[
    Union[
        AddNodeOperation,
        UpdateNodeOperation,
        RenameNodeOperation,
        RemoveNodeOperation,
        ReplaceNodeOperation,
        ExpandNodeOperation,
        ConnectOperation,
        DisconnectOperation,
        BindOperation,
        UnbindOperation,
    ],
    Field(discriminator="op"),
]


class WorkflowPatch(StrictModel):
    """局部修改：服务端在内存副本上重放操作，全量校验通过后一次 CAS 写入。"""

    workflow_id: Uuid
    expected_revision: Annotated[int, Field(ge=1)]
    operations: Annotated[list[WorkflowPatchOperation], Field(min_length=1, max_length=64)]
    rationale: ShortText | None = None
    locked_fields: Annotated[list[PatchLockedField], Field(max_length=64)] = Field(default_factory=list)


class WorkflowPatchSummary(StrictModel):
    node_count: Annotated[int, Field(ge=0)]
    edge_count: Annotated[int, Field(ge=0)]
    module_count: Annotated[int, Field(ge=0)]
    data_binding_count: Annotated[int, Field(ge=0)]
    resource_binding_count: Annotated[int, Field(ge=0)]
    error_count: Annotated[int, Field(ge=0)]
    warning_count: Annotated[int, Field(ge=0)]


class WorkflowPatchPreview(StrictModel):
    """应用前的差异预览：不落库，缺陷以 code/path 对比。"""

    workflow_id: Uuid
    before: WorkflowPatchSummary
    after: WorkflowPatchSummary
    issues_added: Annotated[list[Issue], Field(max_length=MAX_ISSUE_REFS)]
    issues_removed: Annotated[list[Issue], Field(max_length=MAX_ISSUE_REFS)]


class SuggestWorkflowPatchRequest(StrictModel):
    """自然语言修改诉求；模型产出操作序列，服务端重放复核后返回可直接应用的补丁。"""

    instruction: BodyText


class WorkflowVersionSummary(StrictModel):
    id: Uuid
    workflow_id: Uuid
    revision: Annotated[int, Field(ge=1)]
    name: ShortText | None = None
    input_hash: Sha256Hex
    created_at: UtcTimestamp


class WorkflowVersionSummaryPage(StrictModel):
    items: list[WorkflowVersionSummary]
    next_cursor: text(1, 200) | None


class WorkflowVersion(StrictModel):
    """冻结版本：定义与校验报告固化，之后只读。"""

    id: Uuid
    workflow_id: Uuid
    revision: Annotated[int, Field(ge=1)]
    name: ShortText | None = None
    definition: WorkflowDefinition
    validation_report: WorkflowValidationReport
    input_hash: Sha256Hex
    created_at: UtcTimestamp


class HandoffStatus(StrEnum):
    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"


class ExecutionBudget(StrictModel):
    """交接时声明的运行预算；真正的限额由执行器负责执行。"""

    max_steps: Annotated[int, Field(ge=1, le=10000)] = 1000
    max_tokens: Annotated[int, Field(ge=1)] | None = None
    timeout_s: Annotated[float, Field(gt=0)] | None = None


class ExecutionRequest(StrictModel):
    """把冻结版本交给第三部分；本仓库只登记交接，不执行任务。"""

    version_id: Uuid
    inputs: Annotated[dict[Identifier, Any], Field(max_length=100)] = Field(default_factory=dict)
    budget: ExecutionBudget = Field(default_factory=ExecutionBudget)
    permissions: Annotated[list[Identifier], Field(max_length=MAX_ISSUE_REFS)] = Field(
        default_factory=list
    )
    rationale: ShortText | None = None


class ExecutionReceipt(StrictModel):
    id: Uuid
    version_id: Uuid
    workflow_id: Uuid
    input_hash: Sha256Hex
    status: enum_value(HandoffStatus)
    run_id: Uuid | None = None
    reason: ShortText | None = None
    created_at: UtcTimestamp


class ExecutionReceiptPage(StrictModel):
    items: list[ExecutionReceipt]
    next_cursor: text(1, 200) | None


class ExecutorRegistryDocument(StrictModel):
    """执行器注册表投影：能力来自外部配置，未配置时 available=False。"""

    available: bool
    node_types: list[NodeType]
    source: ShortText


class WorkflowExportBundle(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    definition: WorkflowDefinition
    validation_report: WorkflowValidationReport


class ImportWorkflowRequest(StrictModel):
    """导入外部工作流定义：身份与校验报告全部重算，`validation_report` 只用于直接回传导出包。"""

    definition: WorkflowDefinition
    validation_report: WorkflowValidationReport | None = None
    name: text(1, MAX_PLAN_REVISION_NAME) | None = None


class RestoreWorkflowRequest(StrictModel):
    """把冻结版本恢复为草稿；`expected_revision` 是草稿当前版本号（CAS）。"""

    version_id: Uuid
    expected_revision: Annotated[int, Field(ge=1)]


class PlanningRunTasksResponse(StrictModel):
    tasks: list[Task]


class ProjectPage(StrictModel):
    items: list[Project]
    next_cursor: text(1, 200) | None


class SpecRevisionPage(StrictModel):
    items: list[SpecRevision]
    next_cursor: text(1, 200) | None


class PlanRevisionSummaryPage(StrictModel):
    items: list[PlanRevisionSummary]
    next_cursor: text(1, 200) | None


class ApiError(StrictModel):
    """错误体：issues 复用 ValidationReport 的缺陷定位结构。"""

    code: enum_value(ErrorCode)
    message: BodyText
    issues: list[Issue]
    request_id: text(1, 200)


class ErrorEnvelope(StrictModel):
    error: ApiError


PAGE_PARAMETERS = (
    ("limit", "每页数量，默认 20，最大 100"),
    ("cursor", "不透明分页游标"),
)

RULES_VERSION_HEADER = "X-Rules-Version"


@dataclass(frozen=True)
class Operation:
    method: str
    path: str
    operation_id: str
    summary: str
    success_status: int
    response_model: type[StrictModel] | None
    request_model: type[StrictModel] | None = None
    parameters: tuple[tuple[str, str], ...] = ()
    error_codes: tuple[ErrorCode, ...] = ()
    tags: tuple[str, ...] = ()


OPERATIONS: tuple[Operation, ...] = (
    Operation("post", "/projects", "createProject", "创建本地项目", 201, Project, CreateProjectRequest,
              error_codes=(ErrorCode.VALIDATION_FAILED,), tags=("projects",)),
    Operation("get", "/projects", "listProjects", "分页读取项目", 200, ProjectPage, None, PAGE_PARAMETERS,
              tags=("projects",)),
    Operation("post", "/projects/{project_id}/spec-revisions", "createSpecRevision", "保存不可变规格版本", 201,
              SpecRevision, SpecRevisionWriteRequest,
              error_codes=(ErrorCode.VALIDATION_FAILED, ErrorCode.REVISION_CONFLICT), tags=("specs",)),
    Operation("get", "/projects/{project_id}/spec-revisions", "listSpecRevisions", "分页读取规格版本", 200,
              SpecRevisionPage, None, PAGE_PARAMETERS, tags=("specs",)),
    Operation("get", "/spec-revisions/{revision_id}", "getSpecRevision", "读取单个规格版本", 200, SpecRevision,
              error_codes=(ErrorCode.NOT_FOUND,), tags=("specs",)),
    Operation("post", "/spec-validations", "validateSpec", "结构与确定性问题检查，不调用模型", 200,
              ValidationReport, SpecValidationRequest,
              error_codes=(ErrorCode.VALIDATION_FAILED,), tags=("specs",)),
    Operation("post", "/planning-runs", "createPlanningRun", "入队一次规划请求", 202, PlanningRunCreated,
              CreatePlanningRunRequest,
              error_codes=(ErrorCode.VALIDATION_FAILED, ErrorCode.QUEUE_FULL), tags=("planning",)),
    Operation("get", "/planning-runs/{run_id}", "getPlanningRun", "查询规划运行与诊断", 200, PlanningRun,
              error_codes=(ErrorCode.NOT_FOUND,), tags=("planning",)),
    Operation("get", "/planning-runs/{run_id}/tasks", "getPlanningRunTasks", "读取已通过校验的候选任务", 200,
              PlanningRunTasksResponse,
              error_codes=(ErrorCode.NOT_FOUND, ErrorCode.RESULT_NOT_READY), tags=("planning",)),
    Operation("post", "/orchestrations", "orchestratePlan", "确定性拓扑分层与并行批次", 200, PlanDerivation,
              OrchestrationRequest,
              error_codes=(ErrorCode.VALIDATION_FAILED, ErrorCode.NOT_FOUND), tags=("orchestration",)),
    Operation("post", "/workflow-validations", "validateWorkflow", "仅返回校验报告", 200, ValidationReport,
              WorkflowValidationRequest,
              error_codes=(ErrorCode.VALIDATION_FAILED, ErrorCode.NOT_FOUND), tags=("orchestration",)),
    Operation("post", "/projects/{project_id}/plans", "createPlan", "保存首个计划版本", 201, SavePlanResponse,
              SavePlanRequest,
              error_codes=(ErrorCode.VALIDATION_FAILED, ErrorCode.NOT_FOUND), tags=("plans",)),
    Operation("post", "/plans/{plan_id}/revisions", "createPlanRevision", "保存新计划版本（CAS）", 201,
              PlanRevision, SavePlanRevisionRequest,
              error_codes=(ErrorCode.VALIDATION_FAILED, ErrorCode.REVISION_CONFLICT,
                           ErrorCode.IDEMPOTENCY_CONFLICT), tags=("plans",)),
    Operation("get", "/plans/{plan_id}/revisions", "listPlanRevisions", "分页读取计划历史", 200,
              PlanRevisionSummaryPage, None, PAGE_PARAMETERS, tags=("plans",)),
    Operation("get", "/plan-revisions/{revision_id}", "getPlanRevision", "读取计划版本全文", 200, PlanRevision,
              error_codes=(ErrorCode.NOT_FOUND,), tags=("plans",)),
    Operation("get", "/plan-revisions/{revision_id}/layout", "getLayout", "读取画布布局", 200, Layout,
              error_codes=(ErrorCode.NOT_FOUND,), tags=("layout",)),
    Operation("put", "/plan-revisions/{revision_id}/layout", "putLayout", "独立更新画布布局", 200, Layout,
              LayoutWriteRequest,
              error_codes=(ErrorCode.VALIDATION_FAILED, ErrorCode.REVISION_CONFLICT), tags=("layout",)),
    Operation("get", "/plan-revisions/{revision_id}/export", "exportPlanRevision", "导出计划包与快照", 200,
              ExportBundle, None, (("format", "导出格式，当前仅 json"),),
              error_codes=(ErrorCode.NOT_FOUND,), tags=("plans",)),
    Operation("get", "/node-registry", "getNodeRegistry", "读取节点类型与已登记能力（不含凭证）", 200,
              NodeRegistryDocument, None, tags=("workflows",)),
    Operation("post", "/projects/{project_id}/workflows", "createWorkflowDraft", "从已保存计划版本生成工作流草稿",
              201, WorkflowDraft, CreateWorkflowDraftRequest,
              error_codes=(ErrorCode.VALIDATION_FAILED, ErrorCode.NOT_FOUND), tags=("workflows",)),
    Operation("get", "/projects/{project_id}/workflows", "listWorkflowDrafts",
              "分页读取项目下的工作流草稿，供换浏览器后重新发现既有草稿", 200,
              WorkflowDraftPage, None, PAGE_PARAMETERS,
              error_codes=(ErrorCode.NOT_FOUND,), tags=("workflows",)),
    Operation("get", "/workflows/{workflow_id}", "getWorkflowDraft", "读取工作流草稿与最近一次校验报告", 200,
              WorkflowDraft,
              error_codes=(ErrorCode.NOT_FOUND,), tags=("workflows",)),
    Operation("put", "/workflows/{workflow_id}", "saveWorkflowDraft", "保存工作流草稿（CAS）", 200,
              WorkflowDraft, WorkflowDraftWriteRequest,
              error_codes=(ErrorCode.VALIDATION_FAILED, ErrorCode.REVISION_CONFLICT,
                           ErrorCode.IDEMPOTENCY_CONFLICT, ErrorCode.NOT_FOUND), tags=("workflows",)),
    Operation("post", "/workflow-definitions/validate", "validateWorkflowDefinition",
              "校验工作流定义，不落库", 200, WorkflowValidationReport, WorkflowDefinitionValidationRequest,
              error_codes=(ErrorCode.VALIDATION_FAILED,), tags=("workflows",)),
    Operation("post", "/projects/{project_id}/workflow-plan-drafts/preview", "previewWorkflowPlanDraft",
              "把计划草案展开为工作流定义并校验，不落库", 200, WorkflowPlanPreview,
              PreviewWorkflowPlanRequest,
              error_codes=(ErrorCode.VALIDATION_FAILED, ErrorCode.NOT_FOUND), tags=("workflows",)),
    Operation("post", "/projects/{project_id}/workflow-plans", "createWorkflowPlan",
              "生成工作流计划草案（不落库）", 200, WorkflowPlanPreview, CreateWorkflowPlanRequest,
              error_codes=(ErrorCode.VALIDATION_FAILED, ErrorCode.NOT_FOUND), tags=("workflows",)),
    Operation("post", "/projects/{project_id}/workflow-plan-drafts/apply", "applyWorkflowPlanDraft",
              "把通过校验的草案保存为工作流草稿", 201, WorkflowDraft, ApplyWorkflowPlanRequest,
              error_codes=(ErrorCode.VALIDATION_FAILED, ErrorCode.IDEMPOTENCY_CONFLICT,
                           ErrorCode.NOT_FOUND), tags=("workflows",)),
    Operation("post", "/workflows/{workflow_id}/versions", "freezeWorkflow", "冻结当前草稿为只读版本", 201,
              WorkflowVersion, FreezeWorkflowRequest,
              error_codes=(ErrorCode.VALIDATION_FAILED, ErrorCode.REVISION_CONFLICT,
                           ErrorCode.IDEMPOTENCY_CONFLICT, ErrorCode.NOT_FOUND), tags=("workflows",)),
    Operation("get", "/workflows/{workflow_id}/versions", "listWorkflowVersions", "分页读取冻结版本", 200,
              WorkflowVersionSummaryPage, None, PAGE_PARAMETERS,
              error_codes=(ErrorCode.NOT_FOUND,), tags=("workflows",)),
    Operation("get", "/workflow-versions/{version_id}", "getWorkflowVersion", "读取冻结版本全文", 200,
              WorkflowVersion,
              error_codes=(ErrorCode.NOT_FOUND,), tags=("workflows",)),
    Operation("get", "/workflows/{workflow_id}/export", "exportWorkflow", "导出工作流定义与校验报告", 200,
              WorkflowExportBundle, None,
              error_codes=(ErrorCode.NOT_FOUND,), tags=("workflows",)),
    Operation("get", "/workflows/{workflow_id}/layout", "getWorkflowLayout", "读取工作流画布布局", 200,
              WorkflowLayout, None,
              error_codes=(ErrorCode.NOT_FOUND,), tags=("workflows",)),
    Operation("put", "/workflows/{workflow_id}/layout", "saveWorkflowLayout",
              "保存工作流画布布局（独立 CAS）", 200, WorkflowLayout, WorkflowLayoutWriteRequest,
              error_codes=(ErrorCode.REVISION_CONFLICT, ErrorCode.NOT_FOUND), tags=("workflows",)),
    Operation("get", "/execution-capabilities", "getExecutionCapabilities",
              "读取执行器注册表能力（未配置时 available=False）", 200, ExecutorRegistryDocument,
              None, tags=("execution",)),
    Operation("post", "/executions", "createExecutionHandoff",
              "把 execution_ready 的冻结版本交给执行器（幂等登记）", 201, ExecutionReceipt,
              ExecutionRequest,
              error_codes=(ErrorCode.VALIDATION_FAILED, ErrorCode.UNRESOLVED_REFERENCE,
                           ErrorCode.NOT_FOUND, ErrorCode.IDEMPOTENCY_CONFLICT),
              tags=("execution",)),
    Operation("get", "/workflow-versions/{version_id}/executions", "listExecutionHandoffs",
              "分页读取冻结版本的交接历史", 200, ExecutionReceiptPage, None, PAGE_PARAMETERS,
              error_codes=(ErrorCode.NOT_FOUND,), tags=("execution",)),
    Operation("post", "/workflows/{workflow_id}/patch/preview", "previewWorkflowPatch",
              "在内存副本上重放补丁并返回 before/after 摘要，不落库", 200, WorkflowPatchPreview,
              WorkflowPatch,
              error_codes=(ErrorCode.VALIDATION_FAILED, ErrorCode.REVISION_CONFLICT,
                           ErrorCode.NOT_FOUND), tags=("workflows",)),
    Operation("post", "/workflows/{workflow_id}/patch", "applyWorkflowPatch",
              "应用操作序列：整体校验通过后一次 CAS 写入", 200, WorkflowDraft, WorkflowPatch,
              error_codes=(ErrorCode.VALIDATION_FAILED, ErrorCode.REVISION_CONFLICT,
                           ErrorCode.IDEMPOTENCY_CONFLICT, ErrorCode.NOT_FOUND), tags=("workflows",)),
    Operation("post", "/workflows/{workflow_id}/patch/suggest", "suggestWorkflowPatch",
              "按自然语言反馈让模型产出操作序列（最多修复一次）；服务端重放复核，不落库", 200, WorkflowPatch,
              SuggestWorkflowPatchRequest,
              error_codes=(ErrorCode.VALIDATION_FAILED, ErrorCode.NOT_FOUND,
                           ErrorCode.MODEL_FAILED), tags=("workflows",)),
    Operation("post", "/projects/{project_id}/workflows/import", "importWorkflowDraft",
              "导入工作流定义为新草稿（重算身份与校验）", 201, WorkflowDraft, ImportWorkflowRequest,
              error_codes=(ErrorCode.VALIDATION_FAILED, ErrorCode.NOT_FOUND), tags=("workflows",)),
    Operation("post", "/workflows/{workflow_id}/restore", "restoreWorkflowVersion",
              "用冻结版本覆盖草稿（CAS）", 200, WorkflowDraft, RestoreWorkflowRequest,
              error_codes=(ErrorCode.VALIDATION_FAILED, ErrorCode.REVISION_CONFLICT,
                           ErrorCode.IDEMPOTENCY_CONFLICT, ErrorCode.NOT_FOUND), tags=("workflows",)),
)


def operation_path(operation: Operation) -> str:
    return f"{API_PREFIX}{operation.path}"


def request_id_example() -> str:
    return "00000000-0000-4000-8000-000000000000"


__all__ = [
    "AddNodeOperation",
    "ApiError",
    "ApplyWorkflowPlanRequest",
    "BindOperation",
    "ConnectOperation",
    "CreatePlanningRunRequest",
    "CreateProjectRequest",
    "CreateWorkflowDraftRequest",
    "CreateWorkflowPlanRequest",
    "ErrorEnvelope",
    "FreezeWorkflowRequest",
    "DisconnectOperation",
    "ExecutionBudget",
    "ExecutionReceipt",
    "ExecutionReceiptPage",
    "ExecutionRequest",
    "ExecutorRegistryDocument",
    "HandoffStatus",
    "ImportWorkflowRequest",
    "LayoutWriteRequest",
    "Operation",
    "PatchLockedField",
    "OrchestrationRequest",
    "PAGE_PARAMETERS",
    "PAGE_SIZE_MAX",
    "OPERATIONS",
    "PlanningRunTasksResponse",
    "PlanRevisionSummaryPage",
    "PreviewWorkflowPlanRequest",
    "ProjectPage",
    "RemoveNodeOperation",
    "RenameNodeOperation",
    "ReplaceNodeOperation",
    "ExpandNodeOperation",
    "RULES_VERSION",
    "RestoreWorkflowRequest",
    "SuggestWorkflowPatchRequest",
    "SavePlanRequest",
    "SavePlanResponse",
    "SavePlanRevisionRequest",
    "SpecRevisionPage",
    "SpecRevisionWriteRequest",
    "SpecValidationRequest",
    "UnbindOperation",
    "UpdateNodeOperation",
    "WorkflowDefinitionValidationRequest",
    "WorkflowDraft",
    "WorkflowDraftPage",
    "WorkflowDraftSummary",
    "WorkflowDraftWriteRequest",
    "WorkflowExportBundle",
    "WorkflowLayout",
    "WorkflowLayoutWriteRequest",
    "WorkflowPatch",
    "WorkflowPatchOperation",
    "WorkflowPatchPreview",
    "WorkflowPatchSummary",
    "WorkflowPlanPreview",
    "WorkflowValidationRequest",
    "WorkflowVersion",
    "WorkflowVersionSummary",
    "WorkflowVersionSummaryPage",
    "operation_path",
    "request_id_example",
]
