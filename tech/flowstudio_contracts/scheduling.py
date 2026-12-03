"""调度分析契约：关键路径、工期估算、角色负载、冗余依赖、计划版本差异。

这一层只描述"算出来的结构"，不引入任何执行状态；
可执行性风险由 governance 模块基于这里的输出单独判定，避免两处规则漂移。

所有时间单位都是"小时"，且都带 `is_estimate` 语义——它们是排期参考，
不是对交付时间的承诺。
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated

from pydantic import Field

from .base import BodyText, Identifier, StrictModel, enum_value, text
from .constants import MAX_ANALYSIS_TASKS, MAX_ISSUE_REFS
from .validation import TaskEdge


class EffortSource(StrEnum):
    """工期来源：declared 是任务自报，assumed 是规则推导。"""

    DECLARED = "declared"
    ASSUMED = "assumed"


class TaskSchedule(StrictModel):
    """单个任务的 CPM 时间参数；total_float 为 0 即关键任务。"""

    task_id: Identifier
    duration_hours: Annotated[float, Field(gt=0)]
    effort_source: enum_value(EffortSource)
    earliest_start: Annotated[float, Field(ge=0)]
    earliest_finish: Annotated[float, Field(ge=0)]
    latest_start: Annotated[float, Field(ge=0)]
    latest_finish: Annotated[float, Field(ge=0)]
    total_float: Annotated[float, Field(ge=0)]
    is_critical: bool


class RoleLoad(StrictModel):
    """按角色聚合的工时分布；critical_hours 只统计关键任务。"""

    role: Identifier
    task_count: Annotated[int, Field(ge=0)]
    total_hours: Annotated[float, Field(ge=0)]
    critical_hours: Annotated[float, Field(ge=0)]


class CriticalPathReport(StrictModel):
    """关键路径分析结果；valid=false 表示图有环，其余字段为空。"""

    valid: bool
    schedules: Annotated[list[TaskSchedule], Field(max_length=MAX_ANALYSIS_TASKS)]
    critical_path: Annotated[list[Identifier], Field(max_length=MAX_ANALYSIS_TASKS)]
    project_duration_hours: Annotated[float, Field(ge=0)]
    assumed_duration_count: Annotated[int, Field(ge=0)]
    role_loads: Annotated[list[RoleLoad], Field(max_length=MAX_ANALYSIS_TASKS)]
    bottleneck_task_ids: Annotated[list[Identifier], Field(max_length=MAX_ISSUE_REFS)]


class RedundantDependency(StrictModel):
    """冗余边：source→target 可经由 reachable_via 绕行，path 是替代路径。"""

    source: Identifier
    target: Identifier
    reachable_via: Identifier
    path: Annotated[list[Identifier], Field(min_length=3, max_length=MAX_ANALYSIS_TASKS)]


class RedundancyReport(StrictModel):
    """冗余依赖检测结果。

    optimized_edge_count 按真实冗余总数计算；明细列表超过 MAX_ANALYSIS_TASKS 时
    截断并置 truncated=true，真实总数看 redundant_edge_count，不让截断被误读成"只有这些"。
    """

    total_edges: Annotated[int, Field(ge=0)]
    redundant_edge_count: Annotated[int, Field(ge=0)]
    redundant_edges: Annotated[list[RedundantDependency], Field(max_length=MAX_ANALYSIS_TASKS)]
    truncated: bool
    optimized_edge_count: Annotated[int, Field(ge=0)]


class TaskChangeKind(StrEnum):
    ADDED = "added"
    REMOVED = "removed"
    MODIFIED = "modified"


class TaskDelta(StrictModel):
    """单个任务在两个计划版本间的变化；added/removed 的 changed_fields 为空。"""

    task_id: Identifier
    kind: enum_value(TaskChangeKind)
    changed_fields: Annotated[list[str], Field(max_length=64)]


class EdgeDelta(StrictModel):
    """依赖边集合的增删；顺序稳定，便于前端直接 diff。"""

    added: Annotated[list[TaskEdge], Field(max_length=MAX_ANALYSIS_TASKS)]
    removed: Annotated[list[TaskEdge], Field(max_length=MAX_ANALYSIS_TASKS)]


class PlanDiff(StrictModel):
    """两个计划版本的差异摘要；duration_* 由各自 CPM 计算，非工时求和。

    任一版本有环时对应对期为 None 且 *_valid=false：没有关键路径就没有工期，
    给 0 会被前端读成"这个版本不用花时间"。
    """

    base_label: text(0, 200) | None = None
    target_label: text(0, 200) | None = None
    added_task_ids: Annotated[list[Identifier], Field(max_length=MAX_ANALYSIS_TASKS)]
    removed_task_ids: Annotated[list[Identifier], Field(max_length=MAX_ANALYSIS_TASKS)]
    modified_task_ids: Annotated[list[Identifier], Field(max_length=MAX_ANALYSIS_TASKS)]
    task_deltas: Annotated[list[TaskDelta], Field(max_length=MAX_ANALYSIS_TASKS)]
    edge_delta: EdgeDelta
    base_valid: bool
    target_valid: bool
    duration_before_hours: Annotated[float, Field(ge=0)] | None
    duration_after_hours: Annotated[float, Field(ge=0)] | None
    summary: BodyText


__all__ = [
    "CriticalPathReport",
    "EdgeDelta",
    "EffortSource",
    "PlanDiff",
    "RedundancyReport",
    "RedundantDependency",
    "RoleLoad",
    "TaskChangeKind",
    "TaskDelta",
    "TaskSchedule",
]
