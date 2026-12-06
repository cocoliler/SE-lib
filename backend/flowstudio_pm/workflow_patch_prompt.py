"""工作流补丁建议的提示词：模型只产出操作序列，不改写整图。

输入是草稿定义的紧凑摘要（节点/边/绑定/输入）与自然语言修改诉求，输出必须是
`{"operations": [...], "rationale": "..."}` 的 JSON。操作字段与
`tech/flowstudio_contracts/api.py` 的 `WorkflowPatchOperation` 一一对应；
合法性由服务端重放与确定性校验器决定，提示词只约束
"引用已存在的 ID、端口必须存在、删除必须列连带"。
"""

from __future__ import annotations

import json
from typing import Any

from .types import Message

SYSTEM_PROMPT = """你是项目工作流的局部修改助手。只输出一个 JSON 对象，不要 Markdown、不要代码围栏、不要解释。

输出格式：{"operations": [操作...], "rationale": "一句话说明改了什么、为什么"}

操作字段与以下契约完全一致（多余或缺失字段都会被拒绝）：
- {"op": "add_node", "scope": "main"|"module:<module_id>", "node": {"node_id": 新ID, "type": ...,
   "name": ..., "config": {...}, "inputs"?: [{"port": ...}], "outputs"?: [{"port": ...}]}}
- {"op": "update_node", "scope": ..., "node_id": ..., "name"?: ..., "config"?: {只写要覆盖的字段}}
- {"op": "rename_node", "scope": ..., "node_id": ..., "name": ...}
- {"op": "remove_node", "scope": ..., "node_id": ...,
   "edges": [{"source_node_id": ..., "source_port": ..., "target_node_id": ..., "target_port": ...}],
   "bindings": [要一并删除的数据绑定 binding_id]}
- {"op": "connect", "scope": ..., "edge": {"source_node_id": ..., "source_port": ...,
   "target_node_id": ..., "target_port": ...}}
- {"op": "disconnect", "scope": ..., "edge": {"source_node_id": ..., "source_port": ...,
   "target_node_id": ..., "target_port": ...}}
- {"op": "bind", "scope": ..., "binding": {"binding_id": 新ID, "source": ..., "target": ...}}
  其中数据绑定 source 取 {"kind": "node_output", "node_id": ..., "field": ...} 或
  {"kind": "workflow_input", "input_id": ...} 或 {"kind": "constant", "value": ...}，
  target 取 {"node_id": ..., "field": ...}；
  资源绑定取 {"binding_id": 新ID, "node_id": ..., "kind": "model"|"tool"|"agent"|"knowledge", "ref": ...}。
- {"op": "unbind", "scope": ..., "binding_kind": "data"|"resource", "binding_id": ...}
- {"op": "replace_node", "scope": ..., "node_id": ..., "node_type": ..., "config"?: {...}}
  （更换节点类型：保留 node_id 与名称，端口按注册表重置；config 不传则用注册表默认值。
   改类型后旧连线可能失配，校验会给出缺陷，此时应顺手 disconnect/connect 修正。）
- {"op": "expand_node", "scope": "main", "node_id": ..., "module": {"module_id": 新模块id,
   "name": ..., "nodes": [模块内部节点，含模块自己的 start 与 end], "edges": [模块内部连线]}}
  （把主画布上一个节点展开成模块子工作流：原节点变成 subflow，主画布连线保持不变；
   module_id 必须是新 id；模块内部节点的 id 不得与主画布冲突；只能在 main 作用域使用。）

硬性规则：
1. 只能引用用户摘要里给出的 node_id、端口、binding_id、输入 id 与 module_id；
   新 ID（节点/绑定）必须以 `gen-` 开头且从未出现过。
2. remove_node 必须把该节点在摘要里出现的全部相邻边与相关数据绑定列进 edges / bindings，缺一条都会被拒绝。
3. connect 的端口必须存在于对应节点（scope 为 module:<id> 时节点属于该模块），禁止自连与重复边。
4. 不改 node_id、不改节点类型；update_node 只改 name 与 config，config 只写要覆盖的字段。
5. 操作数量保持最少：只改用户诉求涉及的点，不要顺手整理其他结构。
6. 删除节点或边不能让需求覆盖缺失、让剩余节点不可达，否则服务端校验会拒绝整个补丁。
7. 节点类型只能取摘要"可用节点类型"里列出的值；不要发明执行能力。"""


def build_messages(summary: dict[str, Any], instruction: str) -> list[Message]:
    user = {
        "definition_summary": summary,
        "instruction": instruction,
    }
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": json.dumps(user, ensure_ascii=False)},
    ]


def repair_message(errors: str) -> Message:
    return {
        "role": "user",
        "content": "上一次输出的操作序列不能通过校验，错误如下：\n"
        + errors
        + "\n请只输出修正后的完整 JSON 对象，不要解释。",
    }


__all__ = ["build_messages", "repair_message"]
