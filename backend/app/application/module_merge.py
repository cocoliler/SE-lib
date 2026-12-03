"""把一次细化结果确定性合并回完整草稿，并给出可逐项采纳的差异。

合并只做图与契约层面的改写，不调用模型、不猜业务语义：

- 只替换目标模块（或目标任务），其余任务逐字保留；
- 锁定任务永不替换，细化结果里出现同 id 时以锁定版本为准；
- 跨模块依赖通过模块 `outputs` 的交付物 id 找到新生产者；
  找不到具体交付物时退回目标子树的入口任务，避免依赖悬空；
- 模块契约本身不因细化而改变，只把目标模块标记为已细化。

任何无法安全改写的情况都返回可读问题，由调用方落成显式失败，不静默修补。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from flowstudio_contracts import (
    ModuleContract,
    ModuleStatus,
    PlanningScope,
    RefineDiff,
    Task,
    check_module_links,
)


@dataclass(frozen=True, slots=True)
class MergeOutcome:
    """合并结果；problems 非空时 tasks 仅供诊断，不能保存。"""

    tasks: list[Task] = field(default_factory=list)
    modules: list[ModuleContract] = field(default_factory=list)
    diff: RefineDiff = field(
        default_factory=lambda: RefineDiff(
            added_task_ids=[], removed_task_ids=[], changed_task_ids=[]
        )
    )
    problems: list[str] = field(default_factory=list)
    issues_by_module: dict[str, list[str]] = field(default_factory=dict)

    @property
    def valid(self) -> bool:
        return not self.problems


def _task_payload(task: Task) -> dict[str, object]:
    return task.model_dump(mode="json", by_alias=True)


def _module_of(task: Task | None) -> str:
    return task.module_id if task is not None and task.module_id else "未归属"


def _group(problems: Sequence[str], tasks: Sequence[Task], known: set[str]) -> dict[str, list[str]]:
    """把问题按任务 id 归属到模块；无法归属的放在“未归属”。"""
    owners = {task.task_id: _module_of(task) for task in tasks}
    grouped: dict[str, list[str]] = {}
    for problem in problems:
        matched = {owners[item] for item in known if item in problem}
        for module in matched or {"未归属"}:
            grouped.setdefault(module, []).append(problem)
    return grouped


def _index_outputs(tasks: Sequence[Task]) -> dict[str, str]:
    """deliverable id → 生产者任务 id；重复生产者不猜测，后者不覆盖前者。"""
    index: dict[str, str] = {}
    for task in tasks:
        for deliverable in task.deliverables:
            index.setdefault(deliverable.id, task.task_id)
    return index


def _sink_ids(refined: Sequence[Task]) -> list[str]:
    """目标子树里没有下游的出口任务；依赖全部出口等于等待整个模块完成。"""
    used = {dependency for task in refined for dependency in task.dependencies}
    sinks = [task.task_id for task in refined if task.task_id not in used]
    return sinks or [task.task_id for task in refined]


def merge_refinement(
    *,
    scope: PlanningScope,
    modules: Sequence[ModuleContract],
    tasks: Sequence[Task],
    refined: Sequence[Task],
    module_id: str | None = None,
    task_id: str | None = None,
    locked_task_ids: Sequence[str] = (),
) -> MergeOutcome:
    """合并一次 MODULE_REFINE/TASK_REFINE 的结果。"""
    problems: list[str] = []
    locked = set(locked_task_ids)
    base_ids = [task.task_id for task in tasks]

    if scope is PlanningScope.MODULE_REFINE:
        target_module = next((item for item in modules if item.module_id == module_id), None)
        if target_module is None:
            return MergeOutcome(problems=[f"目标模块不存在：{module_id}"])
        if task_id is not None:
            problems.append("MODULE_REFINE 不允许同时指定 task_id")
        replaced = {
            task.task_id
            for task in tasks
            if task.module_id == module_id and task.task_id not in locked
        }
        owner = module_id
    elif scope is PlanningScope.TASK_REFINE:
        target = next((task for task in tasks if task.task_id == task_id), None)
        if target is None:
            return MergeOutcome(problems=[f"目标任务不存在：{task_id}"])
        if target.task_id in locked:
            problems.append(f"目标任务已锁定，不能细化：{target.task_id}")
        replaced = {target.task_id}
        owner = target.module_id
    else:
        return MergeOutcome(problems=[f"不支持的细化范围：{scope.value}"])

    if not refined:
        problems.append("细化结果没有任何任务")

    refined_ids = [task.task_id for task in refined]
    repeated = sorted({item for item in refined_ids if refined_ids.count(item) > 1})
    if repeated:
        problems.append("细化结果的任务 id 重复：" + ", ".join(repeated))
    collisions = sorted(set(refined_ids) & (set(base_ids) - replaced))
    if collisions:
        problems.append("细化结果复用了未替换任务 id：" + ", ".join(collisions))
    locked_hits = sorted(set(refined_ids) & locked)
    if locked_hits:
        problems.append("细化结果试图替换锁定任务：" + ", ".join(locked_hits))

    # 锁定任务优先：细化结果里的同 id 任务直接丢弃，不覆盖已确认内容。
    accepted = [task for task in refined if task.task_id not in locked]
    for task in accepted:
        if owner is not None and task.module_id != owner:
            problems.append(f"细化任务 {task.task_id} 的模块归属应为 {owner}，实际为 {task.module_id or '空'}")
    if problems:
        return MergeOutcome(
            problems=problems,
            issues_by_module=_group(problems, tasks, set(base_ids)),
        )

    owned = [task.model_copy(update={"module_id": owner}) for task in accepted]
    kept = [task for task in tasks if task.task_id not in replaced]
    merged = [*kept, *owned]
    merged_ids = {task.task_id for task in merged}
    producers = _index_outputs(merged)
    sinks = _sink_ids(owned)

    def rewrite(task: Task) -> Task:
        dependencies: list[str] = []
        for dependency in task.dependencies:
            if dependency not in replaced:
                if dependency not in merged_ids:
                    problems.append(f"任务 {task.task_id} 依赖不存在的任务 {dependency}")
                elif dependency != task.task_id:
                    dependencies.append(dependency)
                continue
            if dependency in replaced:
                if task.task_id in refined_ids:
                    # 细化任务引用自己替换掉的旧粗任务没有意义，直接丢弃。
                    continue
                # 被替换的旧任务：优先按输入交付物找到新生产者，否则等待全部出口。
                targets: list[str] = []
                for value in task.inputs:
                    if value.kind == "task" and value.task_id == dependency:
                        producer = producers.get(value.deliverable_id)
                        if producer is not None and producer != task.task_id:
                            targets.append(producer)
                dependencies.extend(targets or sinks)
                continue
        rewritten_inputs = []
        for value in task.inputs:
            if value.kind == "task" and value.task_id in replaced:
                producer = producers.get(value.deliverable_id)
                if producer is None:
                    problems.append(
                        f"任务 {task.task_id} 的输入交付 {value.deliverable_id} 在细化后没有生产者"
                    )
                    continue
                rewritten_inputs.append(value.model_copy(update={"task_id": producer}))
            else:
                rewritten_inputs.append(value)
        unique: list[str] = []
        for dependency in dependencies:
            if dependency not in unique:
                unique.append(dependency)
        return task.model_copy(update={"dependencies": unique, "inputs": rewritten_inputs})

    rewritten = [rewrite(task) for task in merged]

    # 细化任务若依赖被替换的旧任务，属于同一模块的历史引用，直接去掉。
    for task in rewritten:
        if task.task_id in refined_ids:
            cleaned = [item for item in task.dependencies if item not in replaced]
            if cleaned != task.dependencies:
                task.dependencies = cleaned
            for value in task.inputs:
                if value.kind == "task" and value.task_id in replaced:
                    problems.append(f"细化任务 {task.task_id} 仍引用已替换的输入任务 {value.task_id}")

    # 自依赖与重复依赖在这里统一拦截；其余结构交给 build_plan。
    for task in rewritten:
        if task.task_id in task.dependencies:
            problems.append(f"任务 {task.task_id} 不能依赖自身")
        if len(set(task.dependencies)) != len(task.dependencies):
            problems.append(f"任务 {task.task_id} 的依赖存在重复")

    updated_modules = [
        module.model_copy(update={"status": ModuleStatus.REFINED})
        if scope is PlanningScope.MODULE_REFINE and module.module_id == module_id
        else module
        for module in modules
    ]

    problems.extend(check_module_links(updated_modules, rewritten))
    merged_ids = {task.task_id for task in rewritten}
    diff = RefineDiff(
        added_task_ids=sorted(merged_ids - set(base_ids)),
        removed_task_ids=sorted(set(base_ids) - merged_ids),
        changed_task_ids=sorted(
            task.task_id
            for task in rewritten
            if task.task_id in set(base_ids)
            and _task_payload(task) != _task_payload(next(item for item in tasks if item.task_id == task.task_id))
        ),
    )
    return MergeOutcome(
        tasks=rewritten,
        modules=updated_modules,
        diff=diff,
        problems=problems,
        issues_by_module=_group(problems, rewritten, merged_ids),
    )


__all__ = ["MergeOutcome", "merge_refinement"]
