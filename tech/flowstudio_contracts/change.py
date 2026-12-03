"""规格变更契约：版本差异、任务影响范围与增量补丁。

C3（软件工程与工作流引擎）的契约部分，只描述数据形状；
差异计算与影响传播由 `flowstudio_orchestration.incremental` 负责。
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated

from pydantic import Field

from .base import Identifier, StrictModel, Uuid, enum_value
from .constants import MAX_ISSUE_REFS, MAX_REQUIREMENTS, MAX_TASKS
from .planning import PlanningPolicy
from .tasks import Task
from .workflow import PlanDerivation


class ChangeType(StrEnum):
    ADDED = "added"
    REMOVED = "removed"
    MODIFIED = "modified"


class ImpactReason(StrEnum):
    ADDED_REQUIREMENT = "added_requirement"
    MODIFIED_REQUIREMENT = "modified_requirement"
    REMOVED_REQUIREMENT = "removed_requirement"
    DOWNSTREAM = "downstream"


class RequirementChange(StrictModel):
    """单条需求的版本变化；changed_fields 只对 modified 有意义。"""

    requirement_id: Identifier
    change_type: enum_value(ChangeType)
    changed_fields: Annotated[list[Identifier], Field(max_length=16)]


class SpecDiff(StrictModel):
    """两份规格版本的需求级差异；所有 id 列表按字典序稳定输出。"""

    base_revision_id: Uuid
    target_revision_id: Uuid
    product_fields: Annotated[list[Identifier], Field(max_length=16)]
    requirement_changes: Annotated[list[RequirementChange], Field(max_length=MAX_REQUIREMENTS)]
    added_requirement_ids: Annotated[list[Identifier], Field(max_length=MAX_REQUIREMENTS)]
    removed_requirement_ids: Annotated[list[Identifier], Field(max_length=MAX_REQUIREMENTS)]
    modified_requirement_ids: Annotated[list[Identifier], Field(max_length=MAX_REQUIREMENTS)]
    unchanged_requirement_ids: Annotated[list[Identifier], Field(max_length=MAX_REQUIREMENTS)]


class ImpactedTask(StrictModel):
    """受变更影响的任务；direct=false 表示由依赖关系向下游传播。"""

    task_id: Identifier
    reason: enum_value(ImpactReason)
    requirement_ids: Annotated[list[Identifier], Field(max_length=MAX_ISSUE_REFS)]
    direct: bool
    via_task_id: Identifier | None


class ImpactAnalysis(StrictModel):
    """一次变更对现有任务图的影响；不改写任务，只报告范围。"""

    direct_task_ids: Annotated[list[Identifier], Field(max_length=MAX_TASKS)]
    downstream_task_ids: Annotated[list[Identifier], Field(max_length=MAX_TASKS)]
    unaffected_task_ids: Annotated[list[Identifier], Field(max_length=MAX_TASKS)]
    impacted_tasks: Annotated[list[ImpactedTask], Field(max_length=MAX_TASKS)]
    uncovered_added_requirement_ids: Annotated[list[Identifier], Field(max_length=MAX_REQUIREMENTS)]
    orphan_task_ids: Annotated[list[Identifier], Field(max_length=MAX_TASKS)]


class SpecChangeRequest(StrictModel):
    """分析两份规格版本对一组任务的影响；tasks 是当前计划里的任务。"""

    base_revision_id: Uuid
    target_revision_id: Uuid
    tasks: Annotated[list[Task], Field(min_length=1, max_length=MAX_TASKS)]
    policy: PlanningPolicy | None = None


class SpecChangeResponse(StrictModel):
    """差异 + 影响 + 现有任务在目标规格下的重新校验预览（可能 valid=false）。"""

    diff: SpecDiff
    impact: ImpactAnalysis
    preview: PlanDerivation


__all__ = [
    "ChangeType",
    "ImpactAnalysis",
    "ImpactReason",
    "ImpactedTask",
    "RequirementChange",
    "SpecChangeRequest",
    "SpecChangeResponse",
    "SpecDiff",
]
