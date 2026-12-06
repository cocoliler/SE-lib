"""运行期变量池（P5）：消费 DataBinding，缺引用立即报错而不是静默传空。

本模块不执行节点，只把"上游值 / 工作流输入 / 常量"解析成下游字段可读取的变量池，
供第三部分在执行期调用；交接时先做静态可解析性检查。
"""

from __future__ import annotations

from typing import Any

from flowstudio_contracts.workflow_nodes import (
    DataBinding,
    WorkflowDefinition,
    WorkflowNode,
)


class UnresolvedReference(Exception):
    """运行期无法解析的绑定引用。"""

    def __init__(self, path: str, message: str) -> None:
        super().__init__(message)
        self.path = path
        self.message = message


def _declared_fields(node: WorkflowNode, side: str) -> set[str]:
    declared = {
        field
        for port in (getattr(node, side, None) or [])
        for field in getattr(port, "fields", []) or []
    }
    return declared


def _check_scope(
    nodes: list[WorkflowNode],
    bindings: list[DataBinding],
    input_ids: set[str],
    prefix: str,
) -> None:
    by_id = {node.node_id: node for node in nodes}
    for binding in bindings:
        path = prefix + "/data_bindings/" + binding.binding_id
        target = by_id.get(binding.target.node_id)
        if target is None:
            raise UnresolvedReference(path + "/target", f"绑定目标节点不存在：{binding.target.node_id}")
        declared = _declared_fields(target, "inputs")
        if declared and binding.target.field not in declared:
            raise UnresolvedReference(
                path + "/target/field",
                f"{target.node_id} 的输入端口未声明字段 {binding.target.field}",
            )
        source = binding.source
        if source.kind == "workflow_input":
            if source.input_id not in input_ids:
                raise UnresolvedReference(
                    path + "/source/input_id", f"运行期输入未提供：{source.input_id}"
                )
        elif source.kind == "node_output":
            producer = by_id.get(source.node_id)
            if producer is None:
                raise UnresolvedReference(
                    path + "/source/node_id", f"绑定上游节点不存在：{source.node_id}"
                )
            declared = _declared_fields(producer, "outputs")
            if declared and source.field not in declared:
                raise UnresolvedReference(
                    path + "/source/field",
                    f"{producer.node_id} 的输出端口未声明字段 {source.field}",
                )


def check_runtime_bindings(definition: WorkflowDefinition, inputs: dict[str, Any]) -> None:
    """交接前静态检查：所有数据绑定的端点与字段在本次输入下可解析。"""
    input_ids = {str(item.id) for item in definition.inputs}
    provided = {str(key) for key in inputs}
    _check_scope(definition.nodes, definition.data_bindings, input_ids & provided, "")
    for index, module in enumerate(definition.modules or []):
        _check_scope(module.nodes, module.data_bindings, input_ids & provided, f"/modules/{index}")


def resolve_runtime_bindings(
    definition: WorkflowDefinition,
    inputs: dict[str, Any],
    node_outputs: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """生成下游可读取的变量池；任何来源缺失都抛 `UnresolvedReference`。"""

    pool: dict[str, Any] = {}
    scopes = [(definition.nodes, definition.data_bindings, "")]
    scopes.extend(
        (module.nodes, module.data_bindings, f"/modules/{index}")
        for index, module in enumerate(definition.modules or [])
    )
    for _, bindings, prefix in scopes:
        for binding in bindings:
            path = prefix + "/data_bindings/" + binding.binding_id
            source = binding.source
            if source.kind == "constant":
                value = source.value
            elif source.kind == "workflow_input":
                if source.input_id not in inputs:
                    raise UnresolvedReference(
                        path + "/source/input_id", f"运行期输入未提供：{source.input_id}"
                    )
                value = inputs[source.input_id]
            elif source.kind == "node_output":
                produced = node_outputs.get(source.node_id, {})
                if source.field not in produced:
                    raise UnresolvedReference(
                        path + "/source/field",
                        f"{source.node_id} 尚未产生字段 {source.field}",
                    )
                value = produced[source.field]
            else:
                if source.pointer not in inputs:
                    raise UnresolvedReference(
                        path + "/source/pointer", f"规格字段未注入：{source.pointer}"
                    )
                value = inputs[source.pointer]
            pool[binding.target.node_id + "." + binding.target.field] = value
    return pool
