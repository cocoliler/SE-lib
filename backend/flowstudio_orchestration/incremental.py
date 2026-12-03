"""C3 增量变更：规格版本差异 → 任务影响范围 → 下游传播 → 增量补丁。

纯函数边界与 engine 相同：不读数据库、不调用模型、不依赖 FastAPI。
坐标、视口与注释不参与任何计算；这里只回答"改了什么、牵连谁"，
"合并后是否合法"交给 `build_plan` 重新校验，避免第二套规则。
"""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence

from flowstudio_contracts import DesignSpecContent, Task
from flowstudio_contracts.change import (
    ChangeType,
    ImpactAnalysis,
    ImpactReason,
    ImpactedTask,
    RequirementChange,
    SpecDiff,
)

from .graph import scan_dependencies

REQUIREMENT_FIELDS: tuple[str, ...] = ("kind", "text", "priority", "acceptance_criteria")
PRODUCT_FIELDS: tuple[str, ...] = (
    "product_name",
    "background",
    "goals",
    "target_users",
    "technical_constraints",
    "development_constraints",
    "delivery_requirements",
    "acceptance_criteria",
    "supplemental_text",
)


def diff_specs(
    base: DesignSpecContent,
    target: DesignSpecContent,
    *,
    base_revision_id: str,
    target_revision_id: str,
) -> SpecDiff:
    """按需求 ID 比较两份规格；ID 不变即视为同一条需求，只改正文算 modified。"""
    base_by_id = {item.id: item for item in base.requirements}
    target_by_id = {item.id: item for item in target.requirements}

    added = sorted(set(target_by_id) - set(base_by_id))
    removed = sorted(set(base_by_id) - set(target_by_id))
    modified: list[str] = []
    unchanged: list[str] = []
    changes: list[RequirementChange] = []

    for requirement_id in sorted(base_by_id):
        old = base_by_id[requirement_id]
        new = target_by_id.get(requirement_id)
        if new is None:
            changes.append(
                RequirementChange(
                    requirement_id=requirement_id,
                    change_type=ChangeType.REMOVED,
                    changed_fields=[],
                )
            )
            continue
        changed_fields = [
            name for name in REQUIREMENT_FIELDS if getattr(old, name) != getattr(new, name)
        ]
        if changed_fields:
            modified.append(requirement_id)
            changes.append(
                RequirementChange(
                    requirement_id=requirement_id,
                    change_type=ChangeType.MODIFIED,
                    changed_fields=changed_fields,
                )
            )
        else:
            unchanged.append(requirement_id)

    for requirement_id in added:
        changes.append(
            RequirementChange(
                requirement_id=requirement_id,
                change_type=ChangeType.ADDED,
                changed_fields=[],
            )
        )

    changes.sort(key=lambda item: (item.requirement_id, item.change_type.value))
    product_fields = [
        name for name in PRODUCT_FIELDS if getattr(base, name) != getattr(target, name)
    ]

    return SpecDiff(
        base_revision_id=base_revision_id,
        target_revision_id=target_revision_id,
        product_fields=product_fields,
        requirement_changes=changes,
        added_requirement_ids=added,
        removed_requirement_ids=removed,
        modified_requirement_ids=modified,
        unchanged_requirement_ids=unchanged,
    )


def analyze_impact(diff: SpecDiff, tasks: Sequence[Task]) -> ImpactAnalysis:
    """把需求差异映射到任务：直接命中 + 沿依赖向下游传播。

    直接命中只认 `source_requirement_ids`：删除的需求优先于修改的需求。
    下游传播使用任务的 `dependencies`，与编排器的图定义完全一致。
    """
    removed = set(diff.removed_requirement_ids)
    modified = set(diff.modified_requirement_ids)
    added = set(diff.added_requirement_ids)

    direct: dict[str, ImpactedTask] = {}
    for task in tasks:
        referenced = set(task.source_requirement_ids)
        hit_removed = referenced & removed
        hit_modified = referenced & modified
        if hit_removed:
            direct[task.task_id] = ImpactedTask(
                task_id=task.task_id,
                reason=ImpactReason.REMOVED_REQUIREMENT,
                requirement_ids=sorted(hit_removed | hit_modified),
                direct=True,
                via_task_id=None,
            )
        elif hit_modified:
            direct[task.task_id] = ImpactedTask(
                task_id=task.task_id,
                reason=ImpactReason.MODIFIED_REQUIREMENT,
                requirement_ids=sorted(hit_modified),
                direct=True,
                via_task_id=None,
            )

    covered = {requirement_id for task in tasks for requirement_id in task.source_requirement_ids}
    uncovered_added = sorted(added - covered)
    orphan_task_ids = sorted(
        {task.task_id for task in tasks if set(task.source_requirement_ids) & removed}
    )

    scan = scan_dependencies(tasks)
    downstream: list[ImpactedTask] = []
    seen: set[str] = set(direct)
    queue: deque[str] = deque(sorted(direct))
    while queue:
        node = queue.popleft()
        for child in scan.children.get(node, ()):
            if child in seen:
                continue
            seen.add(child)
            downstream.append(
                ImpactedTask(
                    task_id=child,
                    reason=ImpactReason.DOWNSTREAM,
                    requirement_ids=[],
                    direct=False,
                    via_task_id=node,
                )
            )
            queue.append(child)

    impacted = [direct[task_id] for task_id in sorted(direct)] + downstream
    unaffected = sorted({task.task_id for task in tasks} - seen)

    return ImpactAnalysis(
        direct_task_ids=sorted(direct),
        downstream_task_ids=[item.task_id for item in downstream],
        unaffected_task_ids=unaffected,
        impacted_tasks=impacted,
        uncovered_added_requirement_ids=uncovered_added,
        orphan_task_ids=orphan_task_ids,
    )


def merge_tasks(
    base_tasks: Sequence[Task],
    upserts: Sequence[Task] = (),
    remove_task_ids: Sequence[str] = (),
) -> list[Task]:
    """增量补丁：替换或新增指定任务、删除指定任务，其余保持原样。

    不静默修复悬空依赖或重复 task_id；这些问题留给 `build_plan` 在合并后
    以 Issue 形式报告，保持"校验规则只有一套"。
    """
    removed = set(remove_task_ids)
    upsert_by_id = {task.task_id: task for task in upserts}

    merged: list[Task] = []
    for task in base_tasks:
        if task.task_id in removed:
            continue
        merged.append(upsert_by_id.pop(task.task_id, task))
    for task_id in sorted(upsert_by_id):
        merged.append(upsert_by_id[task_id])
    return merged


__all__ = [
    "PRODUCT_FIELDS",
    "REQUIREMENT_FIELDS",
    "analyze_impact",
    "diff_specs",
    "merge_tasks",
]
