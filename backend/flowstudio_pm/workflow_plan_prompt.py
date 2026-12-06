"""工作流 planner 的提示词：只产骨架，配置按节点类型生成。

输入是已保存规格与计划版本里的任务，模型不得发明任务 ID；输出必须是
`WorkflowPlanDraft` 的 JSON。节点配置的必需字段直接取自 `NodeRegistry` 的
`config_schema`，避免提示词与注册表各写一份；`task` 节点的配置仍由服务端从计划版本
派生，模型不写。

modify 复用同一入口：把上一版草案与人工反馈一起交给模型，提示词要求只改被反馈点，
其余结构保持。
"""

from __future__ import annotations

import json
from collections.abc import Sequence

from flowstudio_contracts import SpecRevision
from flowstudio_contracts.node_registry import NODE_SPECS
from flowstudio_contracts.tasks import Task
from flowstudio_contracts.workflow_nodes import NodeType

from .types import Message

_CONFIG_NOTES = {
    NodeType.START: "配置 {\"inputs\": []}，inputs 由服务端按项目输入填充",
    NodeType.TASK: "配置由服务端从任务派生，草案不用写",
    NodeType.MERGE: "配置 {\"strategy\": \"all\"|\"any\"|\"first_success\"}",
    NodeType.END: "配置 {\"outputs\": []}，输出由服务端按叶子节点补齐",
}


def _node_guide() -> str:
    """由注册表生成节点指南：端口、必需配置与当前执行支持保持一致。"""

    lines = ["可用节点（node_type / 端口 / 必需配置）："]
    for node_type in NodeType:
        if node_type in (NodeType.SUBFLOW, NodeType.LOOP):
            continue
        spec = NODE_SPECS[node_type]
        inputs = "/".join(spec.input_ports) or "无输入"
        outputs = "/".join(spec.output_ports) or "无输出"
        note = _CONFIG_NOTES.get(node_type)
        if note is None:
            required = list(spec.config_schema.get("required", []))
            note = "配置必须含 " + "、".join(required) if required else "配置可为空对象"
        lines.append(f"- {node_type.value}：{spec.display_name}，输入 {inputs}，输出 {outputs}；{note}")
    lines.append("不要使用 subflow 或 loop 节点；模块化用 module_plan 表达，循环由人工在画布上添加。")
    return "\n".join(lines)


NODE_GUIDE = _node_guide()

SYSTEM_PROMPT = """你是项目工作流规划器。只输出一个 JSON 对象，不要 Markdown、不要代码围栏、不要解释。

目标是给已保存的计划版本补上执行语义：选择节点类型、连接执行顺序、声明模块分组。
计划可能来自任何领域，不要因为不是软件或 Agent 项目就拒绝；按任务依赖编排即可。
你不负责判断合法性，服务端会用确定性校验器检查；因此不要发明任务、不要编造需求 ID。

硬性规则：
1. 只能引用用户给出的 task_id；每个任务最多出现一次。
2. 工作流必须有且只有一个 start，至少一个 end；所有节点都要能到达。
3. 任务数不超过 max_inline_tasks 时平铺：start → 任务 → end，module_plan 为空。
4. 任务数超过 max_inline_tasks 时使用 module_plan：按 stage 分组，任务只能出现在
   module_plan.task_ids 里，主画布 nodes 只放 start/end（以及必要的人工/条件节点）。
5. 不允许嵌套模块；每个任务恰好属于一个模块。
6. 边只连接存在的节点；condition/human 等多输出节点必须显式写 source_port。
7. declared_outputs 只在确有产出字段时声明，键必须是节点或模块 ID。
8. 非 task 节点的 config 必须满足上面的必需配置；task 节点 config 留 null。
9. 需求覆盖：每个任务节点/模块都要带上它覆盖的 requirement_refs，避免遗漏。
10. 普通任务不要猜成 llm/agent/tool；只有规格明确要求模型推理、工具调用或自主决策时才用。
11. code/http 只在规格明确要求执行脚本或调用外部 API 时使用；鉴权信息不写进配置。
    multi_agent/knowledge_retrieval 只在规格明确要求多角色协同或检索知识库时使用。
12. 提供 previous_draft 与 feedback 时，只改反馈指出的问题，其余节点、边与模块保持
    原样并输出完整新草案；不要只输出差异。

输出结构：
{"title": str, "rationale": str,
 "inputs": [{"id": str, "name": str, "kind": "spec_revision"|"parameter", "required": bool}],
 "nodes": [{"node_id": str, "node_type": str, "name": str, "purpose": str,
            "task_refs": [str], "requirement_refs": [str], "config": object|null}],
 "edges": [{"source_node_id": str, "target_node_id": str,
            "source_port": str|null, "target_port": str|null}],
 "data_bindings": [],
 "declared_outputs": {str: [str]},
 "module_plan": [{"module_id": str, "name": str, "stage": str, "summary": str,
                  "task_ids": [str]}]}"""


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


def build_messages(
    spec_revision: SpecRevision,
    tasks: Sequence[Task],
    instruction: str,
    *,
    max_inline_tasks: int,
    max_module_tasks: int,
    previous_draft: dict | None = None,
    feedback: str | None = None,
) -> list[Message]:
    payload = {
        "spec": _spec_payload(spec_revision),
        "tasks": _tasks_payload(tasks),
        "instruction": instruction,
        "max_inline_tasks": max_inline_tasks,
        "max_module_tasks": max_module_tasks,
    }
    if previous_draft is not None:
        payload["previous_draft"] = previous_draft
        payload["feedback"] = feedback or ""
    heading = "根据下面的规格与任务生成工作流草案：" if previous_draft is None else (
        "根据下面的规格、任务与上一版草案按反馈重生成草案："
    )
    return [
        {"role": "system", "content": f"{SYSTEM_PROMPT}\n\n{NODE_GUIDE}"},
        {"role": "user", "content": heading + "\n" + json.dumps(payload, ensure_ascii=False, indent=2)},
    ]


def repair_message(errors: str) -> Message:
    return {
        "role": "user",
        "content": "上一次输出不能通过契约校验，错误如下：\n"
        + errors
        + "\n请只输出修正后的完整 JSON 对象，不要解释。",
    }


__all__ = ["NODE_GUIDE", "build_messages", "repair_message"]
