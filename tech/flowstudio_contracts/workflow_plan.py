"""工作流计划草案（P2）：planner 只出骨架，配置由节点类型决定。

草案是"生成"与"校验"之间的中间产物：它描述有哪些节点、节点类型、连接与声明输出，
但不落库、不带服务端版本号。展开成 `WorkflowDefinition` 后仍走同一套确定性校验；
`task` 节点的配置与需求引用由计划版本决定，草案不能覆盖。

边界：

* 节点类型只能来自 `NodeRegistry`，未知类型在契约层就被拒绝；
* 草案不包含模块内部结构（`subflow` 节点），模块化生成属于后续增量；
* 资源绑定不在草案里：能力是否登记需要在服务端解析，草案不携带凭证或能力元数据。
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Any

from pydantic import Field, model_validator

from .base import Identifier, RationaleText, ShortText, StrictModel, enum_value
from .constants import MAX_EDGES, MAX_ISSUE_REFS, MAX_TASKS, MAX_TASK_REQUIREMENT_REFS
from .workflow_nodes import DataBinding, NodeType, WorkflowInput


class WorkflowPlanMode(StrEnum):
    """草案的生产方式：确定性展开、TEST fixture 或真实模型。"""

    DETERMINISTIC = "deterministic"
    TEST = "test"
    REAL = "real"


class PlanNode(StrictModel):
    """草案中的一个节点：只声明"做什么"，不要求完整配置。"""

    node_id: Identifier
    node_type: enum_value(NodeType)
    name: ShortText
    purpose: RationaleText = ""
    task_refs: Annotated[list[Identifier], Field(max_length=MAX_TASK_REQUIREMENT_REFS)] = Field(
        default_factory=list
    )
    requirement_refs: Annotated[list[Identifier], Field(max_length=MAX_TASK_REQUIREMENT_REFS)] = Field(
        default_factory=list
    )
    config: dict[str, Any] | None = None


class PlanEdge(StrictModel):
    """草案连线；端口可省略，由节点类型的注册端口推断，多端口节点必须显式指定。"""

    source_node_id: Identifier
    target_node_id: Identifier
    source_port: Identifier | None = None
    target_port: Identifier | None = None


class PlanModule(StrictModel):
    """草案中的模块分组：只声明"哪些任务属于哪个阶段"，内部结构由展开器生成。"""

    module_id: Identifier
    name: ShortText
    stage: Identifier
    summary: RationaleText = ""
    task_ids: Annotated[list[Identifier], Field(min_length=1, max_length=MAX_TASKS)]


class WorkflowPlanDraft(StrictModel):
    """一次生成草案；`declared_outputs` 与 Dify 的 `node_outputs` 同义。"""

    title: ShortText
    rationale: RationaleText = ""
    inputs: Annotated[list[WorkflowInput], Field(max_length=MAX_ISSUE_REFS)] = Field(default_factory=list)
    nodes: Annotated[list[PlanNode], Field(min_length=1, max_length=MAX_TASKS)]
    edges: Annotated[list[PlanEdge], Field(max_length=MAX_EDGES)] = Field(default_factory=list)
    data_bindings: Annotated[list[DataBinding], Field(max_length=MAX_EDGES)] = Field(default_factory=list)
    declared_outputs: Annotated[
        dict[Identifier, Annotated[list[Identifier], Field(max_length=MAX_ISSUE_REFS)]],
        Field(default_factory=dict),
    ] = Field(default_factory=dict)
    module_plan: Annotated[list[PlanModule], Field(max_length=MAX_ISSUE_REFS)] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_ids(self) -> "WorkflowPlanDraft":
        node_ids = [node.node_id for node in self.nodes]
        repeated = {item for item in node_ids if node_ids.count(item) > 1}
        if repeated:
            raise ValueError(f"草案节点 ID 重复：{sorted(repeated)}")
        binding_ids = [binding.binding_id for binding in self.data_bindings]
        repeated = {item for item in binding_ids if binding_ids.count(item) > 1}
        if repeated:
            raise ValueError(f"草案绑定 ID 重复：{sorted(repeated)}")
        module_ids = [module.module_id for module in self.module_plan]
        repeated = {item for item in module_ids if module_ids.count(item) > 1}
        if repeated:
            raise ValueError(f"草案模块 ID 重复：{sorted(repeated)}")
        return self


__all__ = ["PlanEdge", "PlanModule", "PlanNode", "WorkflowPlanDraft", "WorkflowPlanMode"]
