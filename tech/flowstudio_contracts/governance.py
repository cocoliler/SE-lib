"""阶段治理契约：角色门禁、准入退出判定、可执行性风险。

与 scheduling 的分工：
- scheduling 回答"这个计划要多久、哪条链最长"；
- governance 回答"这个计划能不能开工、哪个阶段卡住了、有哪些风险"。

阶段顺序由策略显式给出，不从任务 stage 的出现顺序推断——
推断会让"漏配一个阶段"变成静默通过。
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import Field, model_validator

from .base import BodyText, Identifier, StrictModel, duplicates, enum_value
from .constants import MAX_ANALYSIS_ISSUES, MAX_ANALYSIS_TASKS, MAX_TASKS
from .tasks import Task
from .validation import Issue


class StageRoleRule(StrictModel):
    """阶段角色规则；allowed_roles 为 null 表示不限制。"""

    stage_id: Identifier
    allowed_roles: list[Identifier] | None = None
    required_roles: list[Identifier] = []

    @model_validator(mode="after")
    def _no_duplicates(self) -> StageRoleRule:
        for name in ("allowed_roles", "required_roles"):
            values = getattr(self, name)
            if values is None:
                continue
            repeated = duplicates(values)
            if repeated:
                raise ValueError(f"rules.{name} 存在重复角色：{sorted(repeated)}")
        if self.allowed_roles is not None:
            stray = set(self.required_roles) - set(self.allowed_roles)
            if stray:
                raise ValueError(f"required_roles 不在 allowed_roles 中：{sorted(stray)}")
        return self


class StageGatePolicy(StrictModel):
    """阶段门禁策略；stage_order 决定准入关系，min_completion_ratio 决定退出阈值。"""

    schema_version: Literal["1.0"]
    rules_version: Literal["1.0"]
    stage_order: Annotated[list[Identifier], Field(min_length=1, max_length=MAX_TASKS)]
    rules: Annotated[list[StageRoleRule], Field(max_length=MAX_TASKS)]
    min_completion_ratio: Annotated[float, Field(ge=0, le=1)] = 1.0

    @model_validator(mode="after")
    def _consistent(self) -> StageGatePolicy:
        repeated = duplicates(self.stage_order)
        if repeated:
            raise ValueError(f"stage_order 存在重复阶段：{sorted(repeated)}")
        known = set(self.stage_order)
        rule_stages = [rule.stage_id for rule in self.rules]
        repeated_rules = duplicates(rule_stages)
        if repeated_rules:
            raise ValueError(f"rules 存在重复阶段规则：{sorted(repeated_rules)}")
        stray = set(rule_stages) - known
        if stray:
            raise ValueError(f"rules 引用了未声明顺序的阶段：{sorted(stray)}")
        return self


class StageGateState(StrEnum):
    """阶段状态：BLOCKED 表示被前序阶段卡住，不是自身任务有问题。"""

    NOT_STARTED = "not_started"
    ACTIVE = "active"
    COMPLETED = "completed"
    BLOCKED = "blocked"


class StageGate(StrictModel):
    """单个阶段的完成度与阻塞任务；blocking_task_ids 是尚未完成的任务。"""

    stage_id: Identifier
    state: enum_value(StageGateState)
    total_tasks: Annotated[int, Field(ge=0)]
    completed_tasks: Annotated[int, Field(ge=0)]
    completion_ratio: Annotated[float, Field(ge=0, le=1)]
    blocking_task_ids: Annotated[list[Identifier], Field(max_length=MAX_ANALYSIS_TASKS)]

    @model_validator(mode="after")
    def _counts_match(self) -> StageGate:
        if self.completed_tasks > self.total_tasks:
            raise ValueError("completed_tasks 不能大于 total_tasks")
        return self


class StageGateReport(StrictModel):
    """阶段门禁判定结果；active_stage_id 是第一个未达标的阶段。"""

    stages: Annotated[list[StageGate], Field(max_length=MAX_ANALYSIS_TASKS)]
    active_stage_id: Identifier | None = None
    all_stages_passed: bool
    issues: Annotated[list[Issue], Field(max_length=MAX_ANALYSIS_ISSUES)]


class RiskSeverity(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class ExecutabilityRiskKind(StrEnum):
    INVALID_GRAPH = "INVALID_GRAPH"
    ROLE_OVERLOAD = "ROLE_OVERLOAD"
    CRITICAL_PATH_LONG = "CRITICAL_PATH_LONG"
    WIDE_PARALLEL_BATCH = "WIDE_PARALLEL_BATCH"
    UNESTIMATED_CRITICAL_TASK = "UNESTIMATED_CRITICAL_TASK"
    CRITICAL_ASSUMPTION_ON_PATH = "CRITICAL_ASSUMPTION_ON_PATH"


class ExecutabilityRisk(StrictModel):
    """一条可执行性风险；severity=high 会让 feasible 变为 false。

    task_ids 上限按分析规模放宽：角色超载这类风险天然会带上该角色的全部任务。
    """

    kind: enum_value(ExecutabilityRiskKind)
    severity: enum_value(RiskSeverity)
    message: BodyText
    task_ids: Annotated[list[Identifier], Field(max_length=MAX_ANALYSIS_TASKS)]


class ExecutabilityReport(StrictModel):
    """可执行性评估；阈值随报告返回，便于前端解释判定口径。"""

    feasible: bool
    risks: Annotated[list[ExecutabilityRisk], Field(max_length=MAX_ANALYSIS_ISSUES)]
    role_load_threshold_hours: Annotated[float, Field(gt=0)]
    duration_threshold_hours: Annotated[float, Field(gt=0)]
    max_parallel_width: Annotated[int, Field(gt=0)]


class StageGateRequest(StrictModel):
    """阶段门禁请求；completed_task_ids 是外部传入的完成状态，不落库。"""

    tasks: Annotated[list[Task], Field(min_length=1, max_length=MAX_ANALYSIS_TASKS)]
    completed_task_ids: list[Identifier]
    policy: StageGatePolicy

    @model_validator(mode="after")
    def _completed_unique(self) -> StageGateRequest:
        repeated = duplicates(self.completed_task_ids)
        if repeated:
            raise ValueError(f"completed_task_ids 存在重复：{sorted(repeated)}")
        return self


__all__ = [
    "ExecutabilityReport",
    "ExecutabilityRisk",
    "ExecutabilityRiskKind",
    "RiskSeverity",
    "StageGate",
    "StageGatePolicy",
    "StageGateReport",
    "StageGateRequest",
    "StageGateState",
    "StageRoleRule",
]
