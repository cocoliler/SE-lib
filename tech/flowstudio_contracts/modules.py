"""模块契约：把一份计划切成可独立细化的作用域，同时保持外部引用稳定。

模块不是运行时单元，也不进入调度；它只描述"这块计划负责什么、对外产出什么"。
`outputs` 是稳定契约：粗任务与细化后的任务都必须交付同名（id 相同）的成果，
这样其他模块引用它时不会因为内部任务被替换而失效。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import Field, model_validator

from .base import BodyText, Identifier, ShortText, StrictModel, duplicates, enum_value
from .constants import (
    MAX_BLOCKING_QUESTIONS,
    MAX_MODULE_OUTPUTS,
    MAX_MODULES,
    MAX_TASK_REQUIREMENT_REFS,
    MAX_TASKS,
)
from .tasks import Deliverable, Task


class ModuleComplexity(StrEnum):
    """复杂度只用于提示与预算评估，不改变校验规则。"""

    SMALL = "S"
    MEDIUM = "M"
    LARGE = "L"


class ModuleStatus(StrEnum):
    DRAFT = "draft"
    REFINED = "refined"


class ModuleContract(StrictModel):
    """模块级契约；module_id 在计划内唯一，outputs 的 id 在全计划唯一。"""

    module_id: Identifier
    name: ShortText
    goal: BodyText
    requirement_ids: Annotated[list[Identifier], Field(min_length=1, max_length=MAX_TASK_REQUIREMENT_REFS)]
    depends_on: Annotated[list[Identifier], Field(max_length=MAX_MODULES)]
    outputs: Annotated[list[Deliverable], Field(min_length=1, max_length=MAX_MODULE_OUTPUTS)]
    complexity: enum_value(ModuleComplexity)
    status: enum_value(ModuleStatus) = ModuleStatus.DRAFT

    @model_validator(mode="after")
    def _unique_local_refs(self) -> ModuleContract:
        repeated = duplicates(self.requirement_ids)
        if repeated:
            raise ValueError(f"requirement_ids 存在重复：{sorted(repeated)}")
        repeated = duplicates(self.depends_on)
        if repeated:
            raise ValueError(f"depends_on 存在重复：{sorted(repeated)}")
        if self.module_id in self.depends_on:
            raise ValueError("模块不能依赖自身")
        repeated = duplicates(item.id for item in self.outputs)
        if repeated:
            raise ValueError(f"outputs/id 存在重复：{sorted(repeated)}")
        return self


class ModuleOutlinePayload(StrictModel):
    """模块草案的完整形状：模块契约 + 每模块一个粗任务 + 可选阻塞问题。"""

    schema_version: Literal["1.0"]
    modules: Annotated[list[ModuleContract], Field(max_length=MAX_MODULES)]
    tasks: Annotated[list[Task], Field(max_length=MAX_TASKS)]
    blocking_questions: Annotated[list[BodyText], Field(max_length=MAX_BLOCKING_QUESTIONS)]


def _module_cycles(modules: Sequence[ModuleContract]) -> list[str]:
    known = {module.module_id for module in modules}
    edges = {module.module_id: [item for item in module.depends_on if item in known] for module in modules}
    visiting: set[str] = set()
    done: set[str] = set()
    cyclic: set[str] = set()

    def visit(node: str) -> None:
        if node in done:
            return
        if node in visiting:
            cyclic.add(node)
            return
        visiting.add(node)
        for neighbour in edges[node]:
            visit(neighbour)
        visiting.discard(node)
        done.add(node)

    for module in modules:
        visit(module.module_id)
    return sorted(cyclic)


def check_module_links(
    modules: Sequence[ModuleContract], tasks: Sequence[Task], *, require_all_tasks: bool = False
) -> list[str]:
    """返回模块与任务不一致的可读问题；空列表表示通过。

    保存允许存在未归属模块的任务（人工新增），草案解析则要求每个任务都已归属。
    """
    if not modules:
        return ["模块列表为空"]
    problems: list[str] = []

    repeated = duplicates(module.module_id for module in modules)
    if repeated:
        problems.append("module_id 重复：" + ", ".join(sorted(repeated)))

    known = {module.module_id for module in modules}
    for module in modules:
        missing = sorted(set(module.depends_on) - known)
        if missing:
            problems.append(f"模块 {module.module_id} 依赖不存在的模块：" + ", ".join(missing))
    cycles = _module_cycles(modules)
    if cycles:
        problems.append("模块依赖存在环：" + ", ".join(cycles))

    output_ids = [item.id for module in modules for item in module.outputs]
    repeated_outputs = duplicates(output_ids)
    if repeated_outputs:
        problems.append("模块产出 id 全计划唯一，重复：" + ", ".join(sorted(repeated_outputs)))

    for module in modules:
        owned = [task for task in tasks if task.module_id == module.module_id]
        if not owned:
            problems.append(f"模块 {module.module_id} 没有任何任务")
            continue
        delivered = {item.id: item.text for task in owned for item in task.deliverables}
        missing_outputs = sorted({item.id for item in module.outputs} - set(delivered))
        if missing_outputs:
            problems.append(
                f"模块 {module.module_id} 的产出没有对应交付物：" + ", ".join(missing_outputs)
            )
        renamed = sorted(
            item.id for item in module.outputs if item.id in delivered and delivered[item.id] != item.text
        )
        if renamed:
            problems.append(
                f"模块 {module.module_id} 的产出说明与任务交付物不一致：" + ", ".join(renamed)
            )

    if require_all_tasks:
        unassigned = sorted(task.task_id for task in tasks if task.module_id is None)
        if unassigned:
            problems.append("以下任务没有归属模块：" + ", ".join(unassigned))

    unknown = sorted(
        {task.module_id for task in tasks if task.module_id is not None} - known
    )
    if unknown:
        problems.append("任务引用了不存在的模块：" + ", ".join(unknown))

    return problems


def check_outline_shape(modules: Sequence[ModuleContract], tasks: Sequence[Task]) -> list[str]:
    """OUTLINE 草案额外要求每模块恰好一个粗任务；细化阶段才允许展开。"""
    problems = check_module_links(modules, tasks, require_all_tasks=True)
    counts = Counter(task.module_id for task in tasks)
    expanded = sorted(module_id for module_id, count in counts.items() if count > 1)
    if expanded:
        problems.append("每个模块在草案里只能有 1 个粗任务，先合并：" + ", ".join(item for item in expanded if item))
    return problems


def check_refine_base(
    modules: Sequence[ModuleContract],
    tasks: Sequence[Task],
    *,
    module_id: str | None = None,
    task_id: str | None = None,
    locked_task_ids: Sequence[str] = (),
) -> list[str]:
    """校验细化运行提交的草稿基底；空列表表示可以开始细化。

    基底必须是一份模块与任务彼此一致的草稿：目标存在、锁定任务属于该草稿，
    且未锁定的目标不能被要求细化（否则会产生互相矛盾的指令）。
    """
    if not modules:
        return ["细化需要完整的模块契约"]
    problems = check_module_links(modules, tasks)
    if module_id is None and task_id is None:
        problems.append("细化目标缺失：必须指定 module_id 或 task_id")
    if module_id is not None and module_id not in {module.module_id for module in modules}:
        problems.append(f"目标模块不存在：{module_id}")
    known_tasks = {task.task_id for task in tasks}
    if task_id is not None and task_id not in known_tasks:
        problems.append(f"目标任务不存在：{task_id}")
    repeated = duplicates(locked_task_ids)
    if repeated:
        problems.append("锁定任务重复：" + ", ".join(sorted(repeated)))
    unknown = sorted(set(locked_task_ids) - known_tasks)
    if unknown:
        problems.append("锁定了不存在的任务：" + ", ".join(unknown))
    if task_id is not None and task_id in set(locked_task_ids):
        problems.append(f"目标任务已锁定，不能细化：{task_id}")
    return problems


__all__ = [
    "ModuleComplexity",
    "ModuleContract",
    "ModuleOutlinePayload",
    "ModuleStatus",
    "check_module_links",
    "check_outline_shape",
    "check_refine_base",
]
