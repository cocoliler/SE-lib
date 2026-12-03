"""规划运行契约：PlanningPolicy / PlanningConfig / PlanningRun 与失败诊断。"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import ConfigDict, Field, model_validator

from .base import BodyText, Identifier, StrictModel, UtcTimestamp, Uuid, duplicates, enum_value, text
from .codes import RETRYABLE_RUN_FAILURES, RunFailureCode
from .constants import MAX_MODULES, MAX_PLANNING_ATTEMPTS, MAX_SPEC_CONSTRAINTS, MAX_TASKS
from .modules import ModuleContract, check_module_links
from .tasks import TaskProposal
from .validation import ValidationReport


class Granularity(StrEnum):
    COARSE = "coarse"
    STANDARD = "standard"
    FINE = "fine"


class PlanningScope(StrEnum):
    """规划范围：全量、模块草案、模块细化与单任务子树细化。

    `MODULE_REFINE` 只展开一个模块；`TASK_REFINE` 复用同一合并机制，
    把范围换成选中任务的子树。其余模块与未涉及的任务保持不变。
    """

    FULL = "FULL"
    OUTLINE = "OUTLINE"
    MODULE_REFINE = "MODULE_REFINE"
    TASK_REFINE = "TASK_REFINE"

    @property
    def is_refine(self) -> bool:
        return self in (PlanningScope.MODULE_REFINE, PlanningScope.TASK_REFINE)


class PlanningMode(StrEnum):
    REAL = "REAL"
    TEST = "TEST"


class PlanningStatus(StrEnum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    NEEDS_INPUT = "NEEDS_INPUT"
    FAILED = "FAILED"

    @property
    def is_terminal(self) -> bool:
        return self in (PlanningStatus.SUCCEEDED, PlanningStatus.NEEDS_INPUT, PlanningStatus.FAILED)


class StageEdge(StrictModel):
    """允许的阶段迁移 from→to；JSON 字段名为 from/to。"""

    from_stage: Identifier = Field(alias="from")
    to_stage: Identifier = Field(alias="to")

    model_config = ConfigDict(extra="forbid", strict=True, populate_by_name=True)


class PlanningPolicy(StrictModel):
    """可选过程约束；null 表示不额外限制，缺省即通用规则。"""

    schema_version: Literal["1.0"]
    rules_version: Literal["1.0"]
    allowed_stages: list[Identifier] | None
    allowed_roles: list[Identifier] | None
    allowed_categories: list[Identifier] | None
    allowed_stage_edges: list[StageEdge] | None
    required_categories: list[Identifier]

    @model_validator(mode="after")
    def _consistent_constraints(self) -> PlanningPolicy:
        for name in ("allowed_stages", "allowed_roles", "allowed_categories", "required_categories"):
            values = getattr(self, name)
            if values is None:
                continue
            repeated = duplicates(values)
            if repeated:
                raise ValueError(f"policy.{name} 存在重复值：{sorted(repeated)}")
        if self.allowed_stage_edges is not None:
            pairs = [(edge.from_stage, edge.to_stage) for edge in self.allowed_stage_edges]
            repeated_pairs = duplicates(pairs)
            if repeated_pairs:
                raise ValueError(f"policy.allowed_stage_edges 存在重复迁移：{sorted(repeated_pairs)}")
            if self.allowed_stages is not None:
                allowed = set(self.allowed_stages)
                stray = {stage for pair in pairs for stage in pair} - allowed
                if stray:
                    raise ValueError(f"allowed_stage_edges 引用了未允许的阶段：{sorted(stray)}")
        if self.allowed_categories is not None:
            stray_categories = set(self.required_categories) - set(self.allowed_categories)
            if stray_categories:
                raise ValueError(f"required_categories 不在 allowed_categories 中：{sorted(stray_categories)}")
        return self


class PlanningConfig(StrictModel):
    """请求侧规划参数；服务端解析模型别名后写入快照。"""

    model: text(1, 120)
    granularity: enum_value(Granularity)
    planning_constraints: Annotated[list[BodyText], Field(max_length=MAX_SPEC_CONSTRAINTS)]
    policy: PlanningPolicy | None = None


class TokenUsage(StrictModel):
    prompt_tokens: Annotated[int, Field(ge=0)] | None = None
    completion_tokens: Annotated[int, Field(ge=0)] | None = None
    total_tokens: Annotated[int, Field(ge=0)] | None = None

    @model_validator(mode="after")
    def _total_matches(self) -> TokenUsage:
        parts = (self.prompt_tokens, self.completion_tokens)
        if all(part is not None for part in parts) and self.total_tokens is not None:
            if self.total_tokens != self.prompt_tokens + self.completion_tokens:  # type: ignore[operator]
                raise ValueError("total_tokens 必须等于 prompt_tokens + completion_tokens")
        return self


class RunError(StrictModel):
    """规划失败诊断；retryable 必须与失败码的可重试集合一致。"""

    code: enum_value(RunFailureCode)
    message: BodyText
    provider_request_id: text(1, 200) | None = None
    retryable: bool

    @model_validator(mode="after")
    def _retryable_matches_code(self) -> RunError:
        expected = self.code in RETRYABLE_RUN_FAILURES
        if self.retryable is not expected:
            raise ValueError(f"{self.code} 的 retryable 必须为 {expected}")
        return self


class RefineDiff(StrictModel):
    """细化结果相对提交草稿的三组任务 id；客户端据此逐项采纳。

    只记录 id，不复制任务正文：完整合并结果仍在 `PlanRevision`/`proposal` 里，
    避免同一份任务在两个字段中漂移。
    """

    added_task_ids: Annotated[list[Identifier], Field(max_length=MAX_TASKS)]
    removed_task_ids: Annotated[list[Identifier], Field(max_length=MAX_TASKS)]
    changed_task_ids: Annotated[list[Identifier], Field(max_length=MAX_TASKS)]


class RefineInfo(StrictModel):
    """一次细化运行的来源与差异；仅细化 scope 携带。"""

    scope: enum_value(PlanningScope)
    module_id: Identifier | None = None
    task_id: Identifier | None = None
    base_hash: text(1, 64)
    diff: RefineDiff

    @model_validator(mode="after")
    def _target_matches_scope(self) -> RefineInfo:
        if self.scope is PlanningScope.MODULE_REFINE:
            if self.module_id is None or self.task_id is not None:
                raise ValueError("MODULE_REFINE 必须且只能指定 module_id")
        elif self.scope is PlanningScope.TASK_REFINE:
            if self.task_id is None or self.module_id is not None:
                raise ValueError("TASK_REFINE 必须且只能指定 task_id")
        else:
            raise ValueError("RefineInfo 的 scope 必须是 MODULE_REFINE 或 TASK_REFINE")
        return self


class PlanningRun(StrictModel):
    """单次规划请求。SUCCEEDED 只表示候选通过结构/图校验，不代表已保存或已执行。

    OUTLINE 运行携带模块草案；模块与粗任务必须一一对应，且产出与交付物一致。
    细化运行携带合并后的完整任务与模块契约，`refine.diff` 标明相对提交草稿的变化。
    """

    id: Uuid
    spec_revision_id: Uuid
    mode: enum_value(PlanningMode)
    scope: enum_value(PlanningScope) = PlanningScope.FULL
    module_id: Identifier | None = None
    task_id: Identifier | None = None
    status: enum_value(PlanningStatus)
    config_snapshot: PlanningConfig
    attempt_count: Annotated[int, Field(ge=0, le=MAX_PLANNING_ATTEMPTS)]
    fixture_id: Identifier | None = None
    usage: TokenUsage | None = None
    error: RunError | None = None
    proposal: TaskProposal | None = None
    modules: Annotated[list[ModuleContract], Field(max_length=MAX_MODULES)] | None = None
    refine: RefineInfo | None = None
    validation_report: ValidationReport | None = None
    created_at: UtcTimestamp
    started_at: UtcTimestamp | None = None
    finished_at: UtcTimestamp | None = None

    @model_validator(mode="after")
    def _status_consistency(self) -> PlanningRun:
        if self.mode is PlanningMode.REAL and self.fixture_id is not None:
            raise ValueError("REAL 模式禁止提交 fixture_id")
        if self.mode is PlanningMode.TEST and self.fixture_id is None:
            raise ValueError("TEST 模式必须指定 fixture_id")
        if self.status is PlanningStatus.SUCCEEDED:
            if self.proposal is None or self.validation_report is None:
                raise ValueError("SUCCEEDED 必须同时包含 proposal 与 validation_report")
            if not self.validation_report.valid:
                raise ValueError("SUCCEEDED 的 validation_report.valid 必须为 true")
            if self.proposal.critical_assumption_ids:
                raise ValueError("存在 critical 假设时必须为 NEEDS_INPUT，不能标记 SUCCEEDED")
            if self.error is not None:
                raise ValueError("SUCCEEDED 不允许携带 error")
        if self.status is PlanningStatus.NEEDS_INPUT:
            if self.proposal is None or not self.proposal.blocking_questions:
                raise ValueError("NEEDS_INPUT 必须包含带 blocking_questions 的 proposal")
        if self.status is PlanningStatus.FAILED and self.error is None:
            raise ValueError("FAILED 必须包含 error 诊断")
        if self.status in (PlanningStatus.QUEUED, PlanningStatus.RUNNING) and self.finished_at is not None:
            raise ValueError("未终结的运行不能有 finished_at")
        if self.scope is PlanningScope.OUTLINE:
            if self.refine is not None or self.module_id is not None or self.task_id is not None:
                raise ValueError("OUTLINE 规划不携带细化信息")
            if self.status is PlanningStatus.SUCCEEDED:
                if not self.modules:
                    raise ValueError("OUTLINE 成功必须包含模块草案")
                assert self.proposal is not None  # 上面的 SUCCEEDED 分支已保证
                problems = check_module_links(self.modules, self.proposal.tasks, require_all_tasks=True)
                if problems:
                    raise ValueError("模块草案与任务不一致：" + "；".join(problems))
        elif self.scope.is_refine:
            if self.status is PlanningStatus.SUCCEEDED:
                if not self.modules:
                    raise ValueError("细化成功必须包含完整模块契约")
                if self.refine is None:
                    raise ValueError("细化成功必须包含 refine 差异")
                if self.refine.scope is not self.scope:
                    raise ValueError("refine.scope 必须与运行 scope 一致")
                if (self.refine.module_id, self.refine.task_id) != (self.module_id, self.task_id):
                    raise ValueError("refine 目标与运行目标不一致")
                assert self.proposal is not None
                problems = check_module_links(self.modules, self.proposal.tasks)
                if problems:
                    raise ValueError("细化结果与模块不一致：" + "；".join(problems))
            elif self.refine is not None:
                raise ValueError("未成功的细化运行不携带 refine 差异")
        else:
            if self.modules is not None:
                raise ValueError("FULL 规划不携带模块草案")
            if self.refine is not None or self.module_id is not None or self.task_id is not None:
                raise ValueError("FULL 规划不携带细化信息")
        return self


class PlanningRunCreated(StrictModel):
    id: Uuid
    status: Literal["QUEUED"]
    poll_url: text(1, 300)


__all__ = [
    "Granularity",
    "PlanningConfig",
    "PlanningMode",
    "PlanningPolicy",
    "PlanningRun",
    "PlanningRunCreated",
    "PlanningStatus",
    "RefineDiff",
    "RefineInfo",
    "RunError",
    "StageEdge",
    "TokenUsage",
]
