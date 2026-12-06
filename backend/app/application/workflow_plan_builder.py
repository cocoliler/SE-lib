"""确定性草案：把计划版本转换成 `WorkflowPlanDraft` 的基线实现。

它不调用模型，只复用 `compile_workflow` 的分组与折叠规则，因此：

* 任务数不超过阈值时得到平铺草案（start → 任务 → end）；
* 超过阈值时得到模块化草案（`module_plan` 按阶段分组，主画布只留 start/end）。

生成器（P2 planner）必须产出同构的草案；本函数是"无模型也能演示、也能回归"的兜底，
不得把它说成模型生成结果。
"""

from __future__ import annotations

from collections.abc import Sequence

from flowstudio_contracts.tasks import Task
from flowstudio_contracts.workflow_nodes import NodeType
from flowstudio_contracts.workflow_plan import PlanModule, PlanNode, WorkflowPlanDraft

from ..domain.workflow_compiler import (
    DEFAULT_MAX_INLINE_TASKS,
    DEFAULT_MAX_MODULE_TASKS,
    compile_plan_tasks,
)


def _plan_node(node) -> PlanNode:  # noqa: ANN001 - WorkflowNode 联合类型
    if node.type is NodeType.TASK:
        return PlanNode(
            node_id=node.node_id,
            node_type=NodeType.TASK,
            name=node.name,
            purpose="",
            task_refs=[node.node_id],
        )
    return PlanNode(
        node_id=node.node_id,
        node_type=node.type,
        name=node.name,
        purpose="",
        config=node.config.model_dump(mode="json"),
    )


def build_draft(
    tasks: Sequence[Task],
    *,
    title: str = "确定性草案",
    rationale: str = "由计划版本按固定规则生成，未调用模型。",
    max_inline_tasks: int = DEFAULT_MAX_INLINE_TASKS,
    max_module_tasks: int = DEFAULT_MAX_MODULE_TASKS,
) -> WorkflowPlanDraft:
    definition = compile_plan_tasks(
        tasks,
        max_inline_tasks=max_inline_tasks,
        max_module_tasks=max_module_tasks,
    )
    main_nodes = [node for node in definition.nodes if node.type is not NodeType.SUBFLOW]
    included = {node.node_id for node in main_nodes}
    edges = [
        {
            "source_node_id": edge.source_node_id,
            "target_node_id": edge.target_node_id,
            "source_port": edge.source_port,
            "target_port": edge.target_port,
        }
        for edge in definition.edges
        if edge.source_node_id in included and edge.target_node_id in included
    ]
    stage_of = {task.task_id: task.stage for task in tasks}
    modules = [
        PlanModule(
            module_id=module.module_id,
            name=module.name,
            stage=stage_of.get(module.task_refs[0], "stage") if module.task_refs else "stage",
            summary=module.summary,
            task_ids=list(module.task_refs),
        )
        for module in definition.modules
    ]
    return WorkflowPlanDraft(
        title=title,
        rationale=rationale,
        inputs=list(definition.inputs),
        nodes=[_plan_node(node) for node in main_nodes],
        edges=edges,
        declared_outputs={},
        module_plan=modules,
    )


__all__ = ["build_draft"]
