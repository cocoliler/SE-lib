"""工作流草案的分层生成：骨架 → 类型 → 配置，外加定点修复。

对应讨论记录 7.3「分层生成」：不要要求模型一次性写出所有节点的完整配置。

分层约定：

* 第一层只产出骨架：有哪些节点、节点之间怎么连、任务怎么分模块；
* 第二层为骨架节点挑节点类型，并把多端口节点的端口写清楚；
* 第三层只填这些节点的配置与声明产出；
* 展开后由确定性校验器裁决，第四步只把出问题的节点与边交回模型定点修复。

每层的返回都是独立的 JSON，解析失败由调用方按层重试一次；
装配（把三层合成 `WorkflowPlanDraft`）在这里完成，模型不直接产出最终草案。
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from flowstudio_contracts import SpecRevision
from flowstudio_contracts.node_registry import NODE_SPECS
from flowstudio_contracts.tasks import Task
from flowstudio_contracts.workflow_nodes import NodeType
from flowstudio_contracts.workflow_plan import PlanEdge, PlanModule, PlanNode, WorkflowPlanDraft

from .types import Message

# ---------------------------------------------------------------- 分层数据结构


class _Layer(BaseModel):
    """模型输出容错：多余字段忽略，缺省字段按空值处理。"""

    model_config = ConfigDict(extra="ignore")


class LayerNode(_Layer):
    node_id: str
    name: str = ""
    purpose: str = ""
    task_refs: list[str] = Field(default_factory=list)
    requirement_refs: list[str] = Field(default_factory=list)


class LayerEdge(_Layer):
    source_node_id: str
    target_node_id: str
    source_port: str | None = None
    target_port: str | None = None


class LayerModule(_Layer):
    module_id: str
    name: str = ""
    stage: str = ""
    summary: str = ""
    task_ids: list[str] = Field(default_factory=list)


class SkeletonDraft(_Layer):
    """第一层：任务骨架与依赖。"""

    title: str = "工作流草案"
    rationale: str = ""
    nodes: list[LayerNode] = Field(default_factory=list)
    edges: list[LayerEdge] = Field(default_factory=list)
    module_plan: list[LayerModule] = Field(default_factory=list)


class TypeDraft(_Layer):
    """第二层：节点类型与端口。"""

    node_types: dict[str, str] = Field(default_factory=dict)
    edges: list[LayerEdge] = Field(default_factory=list)


class ConfigDraft(_Layer):
    """第三层：节点配置与声明产出。"""

    node_configs: dict[str, dict[str, Any]] = Field(default_factory=dict)
    declared_outputs: dict[str, list[str]] = Field(default_factory=dict)


class RepairDraft(_Layer):
    """定点修复：只描述要改的节点、边与产出。"""

    nodes: list[LayerNode] = Field(default_factory=list)
    node_types: dict[str, str] = Field(default_factory=dict)
    node_configs: dict[str, dict[str, Any]] = Field(default_factory=dict)
    edges: list[LayerEdge] = Field(default_factory=list)
    declared_outputs: dict[str, list[str]] = Field(default_factory=dict)


# ---------------------------------------------------------------- 提示词


def _node_guide() -> str:
    """由注册表生成节点指南：端口与必需配置只写一份。"""

    lines = ["可用节点（node_type / 端口 / 必需配置）："]
    for node_type in NodeType:
        if node_type in (NodeType.SUBFLOW, NodeType.LOOP):
            continue
        spec = NODE_SPECS[node_type]
        inputs = "/".join(spec.input_ports) or "无输入"
        outputs = "/".join(spec.output_ports) or "无输出"
        required = list(spec.config_schema.get("required", []))
        note = f"配置必须含 {'、'.join(required)}" if required else "配置可为空对象"
        lines.append(f"- {node_type.value}：{spec.display_name}，输入 {inputs}，输出 {outputs}；{note}")
    lines.append("不要使用 subflow 或 loop 节点；模块化用 module_plan 表达，循环由人工在画布上添加。")
    return "\n".join(lines)


NODE_GUIDE = _node_guide()

SKELETON_PROMPT = """你是项目工作流规划器。只输出一个 JSON 对象，不要 Markdown、不要代码围栏、不要解释。

这一轮只产出骨架：有哪些节点、节点之间怎么连、任务怎么分模块。
不要写节点类型，也不要写配置——那是后面两轮的事。
计划可能来自任何领域；按任务依赖编排，不要假设必须是软件或 Agent 项目。

硬性规则：
1. 只能引用用户给出的 task_id；每个任务最多出现一次。
2. 工作流必须有且只有一个 start，至少一个 end；所有节点都要能到达。
3. 任务数不超过 max_inline_tasks 时平铺：start → 任务 → end，module_plan 为空。
4. 任务数超过 max_inline_tasks 时使用 module_plan：按 stage 分组，任务只能出现在
   module_plan.task_ids 里，主画布 nodes 只放 start/end（以及必要的人工/条件节点）。
5. 不允许嵌套模块；每个任务恰好属于一个模块。
6. 需求覆盖：每个任务节点/模块都要带上它覆盖的 requirement_refs。

输出结构：
{"title": str, "rationale": str,
 "nodes": [{"node_id": str, "name": str, "purpose": str,
            "task_refs": [str], "requirement_refs": [str]}],
 "edges": [{"source_node_id": str, "target_node_id": str}],
 "module_plan": [{"module_id": str, "name": str, "stage": str, "summary": str,
                  "task_ids": [str]}]}"""

TYPE_PROMPT = """你是项目工作流规划器。只输出一个 JSON 对象，不要 Markdown、不要代码围栏、不要解释。

这一轮只做两件事：为骨架里的每个节点挑节点类型，并把边的端口写清楚。
不要改节点名字，不要新增节点，也不要写配置。

硬性规则：
1. node_types 要覆盖骨架里的每个节点；普通任务用 task，不要猜成 llm/agent/tool；
   code/http 只在规格明确要求执行脚本或调用外部 API 时使用；
   multi_agent/knowledge_retrieval 只在规格明确要求多角色协同或检索知识库时使用。
2. 端口只能用注册表里登记的端口名；单端口节点可以省略端口。
3. condition/human 等多输出节点必须显式写 source_port（true/false、approved/rejected）。
4. 边只能连接骨架里存在的节点。

输出结构：
{"node_types": {node_id: node_type},
 "edges": [{"source_node_id": str, "target_node_id": str,
            "source_port": str|null, "target_port": str|null}]}"""

CONFIG_PROMPT = """你是项目工作流规划器。只输出一个 JSON 对象，不要 Markdown、不要代码围栏、不要解释。

这一轮只填配置：给已经定好类型的节点写必需配置，并声明确有产出的字段。
task 节点的配置由服务端从计划版本派生，草案里不用写。

硬性规则：
1. node_configs 只写非 task 节点；配置必须满足该类型的必需配置。
2. 不要发明需求 ID，不要改节点类型。
3. declared_outputs 只在确有产出字段时声明，键必须是节点或模块 ID。

输出结构：
{"node_configs": {node_id: {配置对象}},
 "declared_outputs": {node_id: [字段名]}}"""

REPAIR_PROMPT = """你是项目工作流规划器。只输出一个 JSON 对象，不要 Markdown、不要代码围栏、不要解释。

这一轮只修复被点名的问题：下面是草案与确定性校验器给出的缺陷。
只改出问题的节点与边，其余部分原样保留；不要重新设计工作流。

硬性规则：
1. 只允许修改 defects 里出现的节点；不要新增或删除任务。
2. node_configs 必须满足该节点类型的必需配置。
3. 端口只能用注册表里登记的端口名。

输出结构：
{"nodes": [{"node_id": str, "name": str, "purpose": str,
            "task_refs": [str], "requirement_refs": [str]}],
 "node_types": {node_id: node_type},
 "node_configs": {node_id: {配置对象}},
 "edges": [{"source_node_id": str, "target_node_id": str,
            "source_port": str|null, "target_port": str|null}],
 "declared_outputs": {node_id: [字段名]}}"""


def _spec_payload(spec_revision: SpecRevision) -> dict:
    content = spec_revision.content
    return {
        "product_name": content.product_name,
        "goals": list(content.goals),
        "requirements": [
            {
                "id": item.id,
                "kind": item.kind.value,
                "priority": item.priority.value,
                "text": item.text,
            }
            for item in content.requirements
        ],
    }


def _tasks_payload(tasks: Sequence[Task]) -> list[dict]:
    return [
        {
            "task_id": task.task_id,
            "name": task.name,
            "stage": task.stage,
            "dependencies": list(task.dependencies),
            "deliverables": [item.id for item in task.deliverables],
            "requirement_refs": list(task.source_requirement_ids),
        }
        for task in tasks
    ]


def _message(system: str, payload: dict) -> list[Message]:
    return [
        {"role": "system", "content": f"{system}\n\n{NODE_GUIDE}"},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False, indent=2)},
    ]


def build_skeleton_messages(
    spec_revision: SpecRevision,
    tasks: Sequence[Task],
    instruction: str,
    *,
    max_inline_tasks: int,
    max_module_tasks: int,
    previous_draft: dict | None = None,
    feedback: str | None = None,
) -> list[Message]:
    payload: dict[str, Any] = {
        "spec": _spec_payload(spec_revision),
        "tasks": _tasks_payload(tasks),
        "instruction": instruction,
        "max_inline_tasks": max_inline_tasks,
        "max_module_tasks": max_module_tasks,
    }
    if previous_draft is not None:
        payload["previous_draft"] = previous_draft
        payload["feedback"] = feedback or ""
    return _message(SKELETON_PROMPT, payload)


def build_type_messages(
    spec_revision: SpecRevision, tasks: Sequence[Task], skeleton: SkeletonDraft,
) -> list[Message]:
    payload = {
        "spec": _spec_payload(spec_revision),
        "tasks": _tasks_payload(tasks),
        "skeleton": skeleton.model_dump(mode="json"),
    }
    return _message(TYPE_PROMPT, payload)


def build_config_messages(
    spec_revision: SpecRevision, tasks: Sequence[Task],
    skeleton: SkeletonDraft, types: TypeDraft,
) -> list[Message]:
    payload = {
        "spec": _spec_payload(spec_revision),
        "tasks": _tasks_payload(tasks),
        "skeleton": skeleton.model_dump(mode="json"),
        "node_types": types.node_types,
    }
    return _message(CONFIG_PROMPT, payload)


def build_repair_messages(
    spec_revision: SpecRevision, tasks: Sequence[Task],
    draft: WorkflowPlanDraft, defects: Sequence[dict],
) -> list[Message]:
    payload = {
        "spec": _spec_payload(spec_revision),
        "tasks": _tasks_payload(tasks),
        "draft": draft.model_dump(mode="json"),
        "defects": list(defects),
    }
    return _message(REPAIR_PROMPT, payload)


# ---------------------------------------------------------------- 装配与合并


def assemble_draft(
    skeleton: SkeletonDraft, types: TypeDraft, configs: ConfigDraft,
) -> WorkflowPlanDraft:
    """把三层结果装配成最终草案；缺类型按 task 兜底，缺配置留空由服务端派生。"""

    edges = types.edges or skeleton.edges
    nodes: list[PlanNode] = []
    for item in skeleton.nodes:
        node_type = types.node_types.get(item.node_id, NodeType.TASK.value)
        nodes.append(PlanNode(
            node_id=item.node_id,
            node_type=node_type,
            name=item.name or item.node_id,
            purpose=item.purpose,
            task_refs=list(item.task_refs),
            requirement_refs=list(item.requirement_refs),
            config=configs.node_configs.get(item.node_id),
        ))
    modules = [
        PlanModule(
            module_id=item.module_id,
            name=item.name or item.module_id,
            stage=item.stage or "stage",
            summary=item.summary,
            task_ids=list(item.task_ids),
        )
        for item in skeleton.module_plan
    ]
    return WorkflowPlanDraft(
        title=skeleton.title or "工作流草案",
        rationale=skeleton.rationale,
        nodes=nodes,
        edges=[PlanEdge(
            source_node_id=item.source_node_id,
            target_node_id=item.target_node_id,
            source_port=item.source_port,
            target_port=item.target_port,
        ) for item in edges],
        declared_outputs={key: list(value) for key, value in configs.declared_outputs.items()},
        module_plan=modules,
    )


def merge_repairs(draft: WorkflowPlanDraft, repairs: RepairDraft) -> WorkflowPlanDraft:
    """把定点修复结果并回草案：只动被点名的节点与边，其余原样保留。"""

    named = {item.node_id: item for item in repairs.nodes}
    nodes: list[PlanNode] = []
    for node in draft.nodes:
        item = named.get(node.node_id)
        touched = (
            item is not None
            or node.node_id in repairs.node_types
            or node.node_id in repairs.node_configs
        )
        if not touched:
            nodes.append(node)
            continue
        nodes.append(node.model_copy(update={
            "name": item.name if item and item.name else node.name,
            "purpose": item.purpose if item and item.purpose else node.purpose,
            "task_refs": list(item.task_refs) if item and item.task_refs else list(node.task_refs),
            "requirement_refs": (
                list(item.requirement_refs) if item and item.requirement_refs else list(node.requirement_refs)
            ),
            "node_type": repairs.node_types.get(node.node_id, node.node_type),
            "config": repairs.node_configs.get(node.node_id, node.config),
        }))
    edges = draft.edges
    if repairs.edges:
        by_pair = {(item.source_node_id, item.target_node_id): item for item in repairs.edges}
        edges = [
            edge.model_copy(update={
                "source_port": by_pair[(edge.source_node_id, edge.target_node_id)].source_port
                or edge.source_port,
                "target_port": by_pair[(edge.source_node_id, edge.target_node_id)].target_port
                or edge.target_port,
            })
            for edge in draft.edges
            if (edge.source_node_id, edge.target_node_id) in by_pair
        ] or edges
    declared = dict(draft.declared_outputs)
    for key, value in repairs.declared_outputs.items():
        declared[key] = list(value)
    merged = draft.model_copy(update={"nodes": nodes, "edges": edges, "declared_outputs": declared})
    # 合并后重新过一遍契约：模型给的类型与配置不合法时直接失败，不落脏数据。
    return WorkflowPlanDraft.model_validate(merged.model_dump(mode="json"))


__all__ = [
    "CONFIG_PROMPT",
    "ConfigDraft",
    "NODE_GUIDE",
    "REPAIR_PROMPT",
    "RepairDraft",
    "SKELETON_PROMPT",
    "TYPE_PROMPT",
    "SkeletonDraft",
    "TypeDraft",
    "assemble_draft",
    "build_config_messages",
    "build_repair_messages",
    "build_skeleton_messages",
    "build_type_messages",
    "merge_repairs",
]
