"""工作流确定性校验（P1）：结构、配置与执行就绪分开判定。

与 `flowstudio_orchestration` 的分工：编排器负责任务依赖的拓扑与批次推导，
本模块负责类型化工作流的节点/端口/绑定/能力校验。两者都不执行工作流。

模块化工作流按作用域校验：主画布（start / subflow / end）与每个模块内部
（模块自己的 start / task / end）各自跑同一套结构、配置与可达性规则，
因此"点击下钻"看到的子工作流与主工作流受同等约束。
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from typing import Any

from flowstudio_contracts.base import Identifier, canonical_json, sha256_hex
from flowstudio_contracts.codes import IssueCode
from flowstudio_contracts.constants import EXECUTION_PERMISSIONS, FIELD_TYPES, RULES_VERSION
from flowstudio_contracts.node_registry import CapabilityRegistry, NodeSpec, node_spec
from flowstudio_contracts.validation import Coverage, Issue, IssueSeverity, TaskEdge
from flowstudio_contracts.workflow_nodes import (
    ControlEdge,
    DataBinding,
    ExecutionSupport,
    NodeType,
    Port,
    ResourceBinding,
    WorkflowDefinition,
    WorkflowModule,
    WorkflowNode,
    WorkflowReadiness,
    WorkflowValidationReport,
)

from .expressions import (
    ExpressionError, expression_comparisons, expression_references, validate_expression,
)

STRUCTURAL_CODES = frozenset({
    IssueCode.UNKNOWN_NODE_TYPE,
    IssueCode.EDGE_ENDPOINT_MISSING,
    IssueCode.EDGE_PORT_UNKNOWN,
    IssueCode.DUPLICATE_EDGE,
    IssueCode.SELF_EDGE,
    IssueCode.CYCLE,
    IssueCode.NODE_COUNT,
    IssueCode.UNREACHABLE_NODE,
    IssueCode.DEAD_END_PATH,
    IssueCode.INVALID_RESOURCE_BINDING,
    IssueCode.MODULE_REF_MISSING,
    IssueCode.MODULE_NESTED,
    IssueCode.BRANCH_MERGE_MISMATCH,
})
CONFIG_CODES = frozenset({
    IssueCode.INVALID_NODE_CONFIG,
    IssueCode.INVALID_BINDING,
    IssueCode.REQUIRED_UNCOVERED,
    IssueCode.MISSING_INPUT,
    IssueCode.TYPE_MISMATCH,
    IssueCode.INVALID_EXECUTION_POLICY,
})


def _issue(code: IssueCode, message: str, *, path: str, task_ids: Iterable[Identifier] = (),
           edges: Iterable[dict[str, str]] = (), suggestion: str = "",
           severity: IssueSeverity = IssueSeverity.ERROR) -> Issue:
    return Issue(
        code=code,
        severity=severity,
        path=path,
        message=message,
        task_ids=list(task_ids),
        edges=[TaskEdge(**edge) for edge in edges],
        suggestion=suggestion,
    )


def _expression_issues(
    nodes: Sequence[WorkflowNode], bindings: Sequence[DataBinding], input_ids: set[str],
    expression: str, path: str, node_id: str,
) -> list[Issue]:
    """静态检查表达式里的限定引用与比较类型；裸标识符留给第三部分变量池。"""

    issues: list[Issue] = []
    by_id = {node.node_id: node for node in nodes}
    spec_fields = {item.source.field for item in bindings if item.source.kind == "spec_field"}
    for reference in expression_references(expression):
        if "." not in reference:
            continue
        head, field = reference.split(".", 1)
        if head == "inputs" and field not in input_ids:
            issues.append(_issue(IssueCode.INVALID_BINDING,
                                 f"{node_id} 的条件表达式引用了未声明的输入 inputs.{field}",
                                 path=path, task_ids=[node_id],
                                 suggestion="在工作流 inputs 中声明该输入后再引用"))
        elif head == "spec" and spec_fields and field not in spec_fields:
            issues.append(_issue(IssueCode.INVALID_BINDING,
                                 f"{node_id} 的条件表达式引用了未绑定的规格字段 spec.{field}",
                                 path=path, task_ids=[node_id],
                                 suggestion="增加 spec_field 数据绑定，或改用已声明字段"))
        elif head in by_id:
            fields = {name for port in by_id[head].outputs for name in port.fields}
            if fields and field not in fields:
                issues.append(_issue(IssueCode.INVALID_BINDING,
                                     f"{node_id} 的条件表达式引用了 {head} 未产出的字段 {field}",
                                     path=path, task_ids=[node_id, head],
                                     suggestion=f"{head} 的可用输出字段：{'、'.join(sorted(fields))}"))
        elif head not in {"inputs", "spec"}:
            issues.append(_issue(IssueCode.INVALID_BINDING,
                                 f"{node_id} 的条件表达式引用了未知命名空间 {head}",
                                 path=path, task_ids=[node_id],
                                 suggestion="使用 inputs.<id>、spec.<字段> 或 <节点 id>.<输出字段>"))

    def operand_type(text: str) -> str | None:
        if text in {"true", "false"}:
            return "boolean"
        if text == "null":
            return None
        if re.fullmatch(r"\d+(?:\.\d+)?", text):
            return "number"
        if len(text) >= 2 and text[0] in {'"', "'"} and text[-1] == text[0]:
            return "text"
        if "." in text:
            head, field = text.split(".", 1)
            if head in by_id:
                return _field_type(by_id[head].outputs, field)
        return None

    for left, right in expression_comparisons(expression):
        left_type, right_type = operand_type(left), operand_type(right)
        if left_type and right_type and not _types_compatible(left_type, right_type):
            issues.append(_issue(IssueCode.TYPE_MISMATCH,
                                 f"{node_id} 的条件表达式比较了 {left}（{left_type}）与 "
                                 f"{right}（{right_type}），类型不相容",
                                 path=path, task_ids=[node_id],
                                 suggestion="改用同类型字段或字面量后再比较"))
    return issues


def _config_issues(
    nodes: Sequence[WorkflowNode], prefix: str = "", bindings: Sequence[DataBinding] = (),
    input_ids: set[str] | None = None,
) -> list[Issue]:
    issues: list[Issue] = []
    for index, node in enumerate(nodes):
        spec = node_spec(node.type)
        if spec is None:
            issues.append(_issue(IssueCode.UNKNOWN_NODE_TYPE, f"未注册的节点类型：{node.type}",
                                 path=f"{prefix}/nodes/{index}/type", task_ids=[node.node_id],
                                 suggestion="从节点注册中心选择已登记的类型"))
            continue
        config = node.config.model_dump(mode="json")
        required = spec.config_schema.get("required", [])
        missing = [name for name in required if config.get(name) in (None, "", [], {})]
        if missing:
            issues.append(_issue(IssueCode.INVALID_NODE_CONFIG,
                                 f"{node.node_id} 缺少必需配置：{', '.join(missing)}",
                                 path=f"{prefix}/nodes/{index}/config", task_ids=[node.node_id],
                                 suggestion="补齐该节点类型的必需配置后再保存"))
        if node.type is NodeType.CONDITION:
            expression = config.get("expression")
            if isinstance(expression, str) and expression.strip():
                try:
                    validate_expression(expression)
                except ExpressionError as exc:
                    issues.append(_issue(
                        IssueCode.INVALID_NODE_CONFIG,
                        f"{node.node_id} 的条件表达式不合法：{exc}",
                        path=f"{prefix}/nodes/{index}/config/expression",
                        task_ids=[node.node_id],
                        suggestion="使用比较、and/or/not 与括号；不支持函数调用或赋值",
                    ))
                else:
                    issues.extend(_expression_issues(
                        nodes, bindings, input_ids or set(), expression,
                        f"{prefix}/nodes/{index}/config/expression", node.node_id,
                    ))
        if node.type is NodeType.LOOP and config.get("mode") == "for_each" \
                and not str(config.get("item_field") or "").strip():
            issues.append(_issue(
                IssueCode.INVALID_NODE_CONFIG,
                f"{node.node_id} 的 for_each 循环缺少 item_field",
                path=f"{prefix}/nodes/{index}/config/item_field",
                task_ids=[node.node_id],
                suggestion="声明输入集合所在的字段名，或改用 times 模式",
            ))
    return issues


def _port_names(spec: NodeSpec, key: str) -> set[str]:
    return set(getattr(spec, key))


def _edge_issues(nodes: Sequence[WorkflowNode], edges: Sequence[ControlEdge],
                 prefix: str = "") -> tuple[list[Issue], dict[str, list[str]]]:
    issues: list[Issue] = []
    by_id = {node.node_id: node for node in nodes}
    adjacency: dict[str, list[str]] = {node_id: [] for node_id in by_id}
    seen: set[tuple[str, str, str, str]] = set()

    for index, edge in enumerate(edges):
        path = f"{prefix}/edges/{index}"
        source = by_id.get(edge.source_node_id)
        target = by_id.get(edge.target_node_id)
        if source is None or target is None:
            missing = edge.source_node_id if source is None else edge.target_node_id
            issues.append(_issue(IssueCode.EDGE_ENDPOINT_MISSING, f"连线引用了不存在的节点：{missing}",
                                 path=path, task_ids=[item for item in (edge.source_node_id, edge.target_node_id) if item in by_id],
                                 suggestion="修正端点，或先创建对应节点"))
            continue
        if edge.source_node_id == edge.target_node_id:
            issues.append(_issue(IssueCode.SELF_EDGE, f"{edge.source_node_id} 不允许连接自身",
                                 path=path, task_ids=[edge.source_node_id]))
            continue
        source_spec = node_spec(source.type)
        target_spec = node_spec(target.type)
        if source_spec and edge.source_port not in _port_names(source_spec, "output_ports"):
            issues.append(_issue(IssueCode.EDGE_PORT_UNKNOWN, f"{source.node_id} 没有输出端口 {edge.source_port}",
                                 path=f"{path}/source_port", task_ids=[source.node_id]))
        if target_spec and edge.target_port not in _port_names(target_spec, "input_ports"):
            issues.append(_issue(IssueCode.EDGE_PORT_UNKNOWN, f"{target.node_id} 没有输入端口 {edge.target_port}",
                                 path=f"{path}/target_port", task_ids=[target.node_id]))
        signature = (edge.source_node_id, edge.source_port, edge.target_node_id, edge.target_port)
        if signature in seen:
            issues.append(_issue(IssueCode.DUPLICATE_EDGE,
                                 f"{edge.source_node_id} → {edge.target_node_id} 的连线重复",
                                 path=path, task_ids=[edge.source_node_id, edge.target_node_id]))
        seen.add(signature)
        adjacency[edge.source_node_id].append(edge.target_node_id)
    return issues, adjacency


def _cycle(adjacency: dict[str, list[str]]) -> list[str]:
    visiting: set[str] = set()
    visited: set[str] = set()
    stack: list[str] = []

    def walk(node: str) -> list[str]:
        if node in visiting:
            return [*stack[stack.index(node):], node]
        if node in visited:
            return []
        visiting.add(node)
        stack.append(node)
        for following in adjacency.get(node, ()):
            found = walk(following)
            if found:
                return found
        stack.pop()
        visiting.discard(node)
        visited.add(node)
        return []

    for node in adjacency:
        found = walk(node)
        if found:
            return found
    return []


def _reachable_from(adjacency: dict[str, list[str]], start: str) -> set[str]:
    seen = {start}
    queue = [start]
    while queue:
        for following in adjacency.get(queue.pop(), ()):
            if following not in seen:
                seen.add(following)
                queue.append(following)
    return seen


def _topology_issues(nodes: Sequence[WorkflowNode], adjacency: dict[str, list[str]],
                     prefix: str = "") -> list[Issue]:
    issues: list[Issue] = []
    starts = [node.node_id for node in nodes if node.type is NodeType.START]
    ends = [node.node_id for node in nodes if node.type is NodeType.END]
    if len(starts) != 1:
        issues.append(_issue(IssueCode.NODE_COUNT, f"需要且只能有一个 start 节点，当前 {len(starts)} 个",
                             path=f"{prefix}/nodes", task_ids=starts))
    if not ends:
        issues.append(_issue(IssueCode.NODE_COUNT, "工作流缺少 end 节点", path=f"{prefix}/nodes"))

    cycle = _cycle(adjacency)
    if cycle:
        issues.append(_issue(IssueCode.CYCLE, f"检测到循环依赖：{' → '.join(cycle)}", path=f"{prefix}/edges",
                             task_ids=cycle, edges=[{"source": cycle[i], "target": cycle[i + 1]}
                                                    for i in range(len(cycle) - 1)],
                             suggestion="打断其中一条依赖后再保存"))

    if len(starts) == 1:
        reached = _reachable_from(adjacency, starts[0])
        for node in nodes:
            if node.node_id not in reached:
                issues.append(_issue(IssueCode.UNREACHABLE_NODE, f"{node.node_id} 从 start 不可达",
                                     path=f"{prefix}/nodes", task_ids=[node.node_id],
                                     suggestion="补充上游连线，或从工作流中删除该节点"))

    reverse: dict[str, list[str]] = {node.node_id: [] for node in nodes}
    for source, targets in adjacency.items():
        for target in targets:
            reverse[target].append(source)
    if ends:
        can_finish: set[str] = set()
        queue = list(ends)
        while queue:
            current = queue.pop()
            if current in can_finish:
                continue
            can_finish.add(current)
            queue.extend(reverse[current])
        for node in nodes:
            if node.node_id not in can_finish:
                issues.append(_issue(IssueCode.DEAD_END_PATH,
                                     f"{node.node_id} 无法到达 end，执行路径不完整",
                                     path=f"{prefix}/nodes", task_ids=[node.node_id],
                                     suggestion="补充到 end 的下游路径"))
    return issues


def _branch_issues(nodes: Sequence[WorkflowNode], edges: Sequence[ControlEdge],
                   prefix: str = "") -> list[Issue]:
    """条件与人工节点的两个分支都要有出口；汇合至少接两个上游。"""

    issues: list[Issue] = []
    ports_used: dict[str, set[str]] = {}
    for edge in edges:
        ports_used.setdefault(edge.source_node_id, set()).add(edge.source_port)
    incoming: dict[str, int] = {}
    for edge in edges:
        incoming[edge.target_node_id] = incoming.get(edge.target_node_id, 0) + 1

    for index, node in enumerate(nodes):
        if node.type in {NodeType.CONDITION, NodeType.HUMAN}:
            spec = node_spec(node.type)
            assert spec is not None
            unused = [port for port in spec.output_ports if port not in ports_used.get(node.node_id, set())]
            if unused:
                issues.append(_issue(IssueCode.INVALID_NODE_CONFIG,
                                     f"{node.node_id} 的分支没有出口：{', '.join(unused)}",
                                     path=f"{prefix}/nodes/{index}", task_ids=[node.node_id],
                                     suggestion="为每个分支补一条下游连线"))
        if node.type is NodeType.MERGE and incoming.get(node.node_id, 0) < 2:
            issues.append(_issue(IssueCode.INVALID_NODE_CONFIG,
                                 f"{node.node_id} 是汇合节点，但上游少于两个",
                                 path=f"{prefix}/nodes/{index}", task_ids=[node.node_id],
                                 suggestion="并行分支应汇合到同一 merge 节点，或改用普通任务节点"))
    return issues


def _branch_merge_issues(nodes: Sequence[WorkflowNode], edges: Sequence[ControlEdge],
                        prefix: str = "") -> list[Issue]:
    """条件分支与汇合必须配对：所有分支要汇合到同一个 merge 节点。

    只在「至少一个分支连到 merge」时检查；完全不连汇合的分支由
    「分支必须有出口」规则负责，不在这里重复报错。
    """

    issues: list[Issue] = []
    by_id = {node.node_id: node for node in nodes}
    targets: dict[str, dict[str, set[str]]] = {}
    for edge in edges:
        source = by_id.get(edge.source_node_id)
        if source is None or source.type not in {NodeType.CONDITION, NodeType.HUMAN}:
            continue
        targets.setdefault(source.node_id, {}).setdefault(edge.source_port, set()).add(edge.target_node_id)

    for index, node in enumerate(nodes):
        if node.type not in {NodeType.CONDITION, NodeType.HUMAN}:
            continue
        spec = node_spec(node.type)
        assert spec is not None
        by_branch = {port: {item for item in reached if _is_merge(by_id, item)}
                     for port, reached in targets.get(node.node_id, {}).items()}
        merges = {merge for reached in by_branch.values() for merge in reached}
        if not merges:
            continue
        if len(merges) > 1:
            issues.append(_issue(IssueCode.BRANCH_MERGE_MISMATCH,
                                 f"{node.node_id} 的分支汇合到了不同的 merge 节点：{'、'.join(sorted(merges))}",
                                 path=f"{prefix}/nodes/{index}", task_ids=[node.node_id],
                                 suggestion="所有分支应汇合到同一个 merge 节点"))
            continue
        merge = next(iter(merges))
        missing = [port for port in spec.output_ports
                   if merge not in by_branch.get(port, set())]
        if missing:
            issues.append(_issue(IssueCode.BRANCH_MERGE_MISMATCH,
                                 f"{node.node_id} 的分支没有全部汇合到 {merge}：缺少 {'、'.join(missing)}",
                                 path=f"{prefix}/nodes/{index}", task_ids=[node.node_id],
                                 suggestion="补齐分支到该 merge 节点的连线，或让所有分支走同一条路径"))
    return issues


def _is_merge(by_id: dict[str, WorkflowNode], node_id: str) -> bool:
    node = by_id.get(node_id)
    return node is not None and node.type is NodeType.MERGE


def _field_type(ports: Sequence[Port], field: str) -> str | None:
    """取字段声明的类型注解；没有声明返回 None（表示不约束）。"""

    for port in ports:
        if field in port.field_types:
            return port.field_types[field]
    return None


def _types_compatible(source: str, target: str) -> bool:
    """类型相容：相同，或任一侧是通配类型 any。"""

    return source == target or "any" in (source, target)


def _type_issues(nodes: Sequence[WorkflowNode], bindings: Sequence[DataBinding],
                 prefix: str = "") -> list[Issue]:
    """字段类型注解：未知类型报错；上下游都声明类型时必须相容。"""

    issues: list[Issue] = []
    by_id = {node.node_id: node for node in nodes}
    for index, node in enumerate(nodes):
        for port in (*node.inputs, *node.outputs):
            for field, type_name in port.field_types.items():
                if type_name not in FIELD_TYPES:
                    issues.append(_issue(IssueCode.INVALID_NODE_CONFIG,
                                         f"{node.node_id} 的字段 {field} 声明了未知类型 {type_name}",
                                         path=f"{prefix}/nodes/{index}", task_ids=[node.node_id],
                                         suggestion=f"类型只支持：{'、'.join(FIELD_TYPES)}"))
    for index, binding in enumerate(bindings):
        source = binding.source
        if source.kind != "node_output":
            continue
        producer = by_id.get(source.node_id)
        target = by_id.get(binding.target.node_id)
        if producer is None or target is None:
            continue
        source_type = _field_type(producer.outputs, source.field)
        target_type = _field_type(target.inputs, binding.target.field)
        if source_type is None or target_type is None:
            continue
        if not _types_compatible(source_type, target_type):
            issues.append(_issue(IssueCode.TYPE_MISMATCH,
                                 f"{source.node_id}.{source.field} 的类型 {source_type} 与 "
                                 f"{target.node_id}.{binding.target.field} 的类型 {target_type} 不相容",
                                 path=f"{prefix}/data_bindings/{index}",
                                 task_ids=[source.node_id, target.node_id],
                                 suggestion="统一两侧字段类型，或改用类型相容的字段"))
    return issues


def _input_coverage_issues(nodes: Sequence[WorkflowNode], bindings: Sequence[DataBinding],
                           prefix: str = "") -> list[Issue]:
    """节点声明的输入字段必须有数据绑定提供。

    只检查「已经用绑定喂过这个节点」的节点：声明了字段却没有绑定的节点，
    其字段可能由运行期输入提供（如执行交接的全局输入），不据此判错；
    但一旦开始绑定，声明的字段就必须全部覆盖，避免半接线。
    """

    issues: list[Issue] = []
    provided: dict[str, set[str]] = {}
    for binding in bindings:
        provided.setdefault(binding.target.node_id, set()).add(binding.target.field)
    for index, node in enumerate(nodes):
        declared = {name for port in node.inputs for name in port.fields}
        if not declared or node.node_id not in provided:
            continue
        missing = sorted(declared - provided[node.node_id])
        if missing:
            issues.append(_issue(IssueCode.MISSING_INPUT,
                                 f"{node.node_id} 的输入字段没有数据绑定：{'、'.join(missing)}",
                                 path=f"{prefix}/nodes/{index}/inputs", task_ids=[node.node_id],
                                 suggestion="补上对应数据绑定，或删掉多余的输入字段声明"))
    return issues


def _policy_issues(nodes: Sequence[WorkflowNode], prefix: str = "") -> tuple[list[Issue], list[Issue]]:
    """节点级执行策略：权限标识必须不重复，且落在已知作用域清单内。

    返回 (错误, 警告)：未知权限只给警告——权限词表会随执行器能力扩展，
    先提示再收紧，不因此拦住草稿保存。
    """

    errors: list[Issue] = []
    warnings: list[Issue] = []
    for index, node in enumerate(nodes):
        seen: set[str] = set()
        for permission in node.execution_policy.permission:
            if permission in seen:
                errors.append(_issue(IssueCode.INVALID_EXECUTION_POLICY,
                                     f"{node.node_id} 的执行策略里权限 {permission} 重复",
                                     path=f"{prefix}/nodes/{index}/execution_policy",
                                     task_ids=[node.node_id],
                                     suggestion="同一权限只声明一次"))
                continue
            seen.add(permission)
            if permission not in EXECUTION_PERMISSIONS:
                warnings.append(_issue(IssueCode.UNKNOWN_PERMISSION,
                                       f"{node.node_id} 的执行策略里权限 {permission} 不在已知作用域清单内",
                                       path=f"{prefix}/nodes/{index}/execution_policy",
                                       task_ids=[node.node_id],
                                       suggestion=f"可用权限：{'、'.join(EXECUTION_PERMISSIONS)}",
                                       severity=IssueSeverity.WARNING))
    return errors, warnings


def _definition_policy_issues(policy: dict[str, Any]) -> list[Issue]:
    """工作流级执行策略是自由字典，取值域在这里兜底。"""

    issues: list[Issue] = []

    def positive_number(name: str) -> None:
        value = policy.get(name)
        if value is None:
            return
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            issues.append(_issue(IssueCode.INVALID_EXECUTION_POLICY,
                                 f"工作流级执行策略的 {name} 必须大于 0，实际为 {value!r}",
                                 path="/execution_policy",
                                 suggestion="改成正数，或删掉该项"))

    positive_number("timeout_s")
    positive_number("budget_tokens")

    retry = policy.get("retry")
    if retry is not None and (isinstance(retry, bool) or not isinstance(retry, int) or not 0 <= retry <= 5):
        issues.append(_issue(IssueCode.INVALID_EXECUTION_POLICY,
                             f"工作流级执行策略的 retry 必须在 0–5 之间，实际为 {retry!r}",
                             path="/execution_policy", suggestion="改成 0–5 的整数"))
    max_steps = policy.get("max_steps")
    if max_steps is not None and (isinstance(max_steps, bool) or not isinstance(max_steps, int) or max_steps < 1):
        issues.append(_issue(IssueCode.INVALID_EXECUTION_POLICY,
                             f"工作流级执行策略的 max_steps 至少为 1，实际为 {max_steps!r}",
                             path="/execution_policy", suggestion="改成不小于 1 的整数"))
    return issues


def _binding_issues(nodes: Sequence[WorkflowNode], bindings: Sequence[DataBinding],
                    input_ids: set[str], prefix: str = "",
                    edges: Sequence[ControlEdge] = ()) -> list[Issue]:
    issues: list[Issue] = []
    by_id = {node.node_id: node for node in nodes}
    adjacency: dict[str, set[str]] = {}
    for edge in edges:
        adjacency.setdefault(edge.source_node_id, set()).add(edge.target_node_id)
    downstream_cache: dict[str, set[str]] = {}

    def downstream(node_id: str) -> set[str]:
        cached = downstream_cache.get(node_id)
        if cached is not None:
            return cached
        seen: set[str] = set()
        queue = [node_id]
        while queue:
            current = queue.pop()
            for nxt in adjacency.get(current, ()):
                if nxt not in seen:
                    seen.add(nxt)
                    queue.append(nxt)
        downstream_cache[node_id] = seen
        return seen

    for index, binding in enumerate(bindings):
        path = f"{prefix}/data_bindings/{index}"
        target = by_id.get(binding.target.node_id)
        if target is None:
            issues.append(_issue(IssueCode.INVALID_BINDING,
                                 f"数据绑定指向不存在的节点 {binding.target.node_id}",
                                 path=path, suggestion="选择已存在的节点作为目标"))
        else:
            # 没有输入端口的节点（start 之类）不接收数据绑定。
            if not target.inputs:
                issues.append(_issue(IssueCode.INVALID_BINDING,
                                     f"{target.node_id} 没有输入端口，不能接收数据绑定",
                                     path=path, task_ids=[target.node_id],
                                     suggestion="把绑定目标改到有输入端口的节点上"))
            declared_inputs = {name for port in target.inputs for name in port.fields}
            # 只有显式声明了输入字段才做严格检查；未声明时保持 P1 的宽松行为。
            if declared_inputs and binding.target.field not in declared_inputs:
                issues.append(_issue(IssueCode.INVALID_BINDING,
                                     f"{target.node_id} 未声明输入字段 {binding.target.field}",
                                     path=path, task_ids=[target.node_id],
                                     suggestion="在目标节点的输入端口声明该字段，或改用已声明的字段"))
        source = binding.source
        if source.kind == "node_output":
            producer = by_id.get(source.node_id)
            if producer is None:
                issues.append(_issue(IssueCode.INVALID_BINDING,
                                     f"数据绑定引用了不存在的上游 {source.node_id}",
                                     path=path, suggestion="修正上游节点引用"))
            else:
                fields = {name for port in producer.outputs for name in port.fields}
                if source.field not in fields:
                    issues.append(_issue(IssueCode.INVALID_BINDING,
                                         f"{source.node_id} 没有产出字段 {source.field}",
                                         path=path, task_ids=[source.node_id],
                                         suggestion="改为引用已有的交付物字段"))
                elif target is not None and target.node_id not in downstream(source.node_id):
                    issues.append(_issue(IssueCode.INVALID_BINDING,
                                         f"{source.node_id} 不在 {target.node_id} 的上游，绑定在执行路径上不可获得",
                                         path=path, task_ids=[source.node_id, target.node_id],
                                         suggestion="把上游节点接到目标之前，或改为引用真正的上游产物"))
        elif source.kind == "workflow_input" and source.input_id not in input_ids:
            issues.append(_issue(IssueCode.INVALID_BINDING, f"未声明的全局输入 {source.input_id}",
                                 path=path, suggestion="在 inputs 中声明后再引用"))
    return issues


def _resource_binding_issues(nodes: Sequence[WorkflowNode],
                             bindings: Sequence[ResourceBinding],
                             capabilities: CapabilityRegistry | None,
                             prefix: str = "") -> list[Issue]:
    issues: list[Issue] = []
    by_id = {node.node_id: node for node in nodes}
    for index, binding in enumerate(bindings):
        path = f"{prefix}/resource_bindings/{index}"
        node = by_id.get(binding.node_id)
        if node is None:
            issues.append(_issue(IssueCode.INVALID_RESOURCE_BINDING,
                                 f"资源绑定指向不存在的节点 {binding.node_id}", path=path,
                                 suggestion="资源只能挂到已存在的节点上"))
            continue
        # 某一类能力完全未配置时不做存在性校验，避免把旧草稿和历史证据一刀切判失败；
        # 只要该类有登记项，引用就必须命中，防止拼错 ref 静默落库。
        if capabilities is not None and capabilities.list(binding.kind) \
                and capabilities.get(binding.kind, binding.ref) is None:
            issues.append(_issue(IssueCode.INVALID_RESOURCE_BINDING,
                                 f"能力引用 {binding.ref} 未登记", path=path, task_ids=[node.node_id],
                                 suggestion="先在能力注册中心登记模型/工具/Agent/知识库"))
        allowed = {
            "model": {NodeType.LLM, NodeType.AGENT},
            "tool": {NodeType.AGENT, NodeType.TOOL, NodeType.TASK},
            "agent": {NodeType.AGENT, NodeType.MULTI_AGENT},
            "knowledge": {NodeType.KNOWLEDGE_RETRIEVAL},
        }[binding.kind]
        if node.type not in allowed:
            issues.append(_issue(IssueCode.INVALID_RESOURCE_BINDING,
                                 f"{node.node_id} 不能挂载 {binding.kind} 能力", path=path,
                                 task_ids=[node.node_id]))
    return issues


# 需要显式挂载能力引用的节点；code/http 由执行器直接运行，没有可挂载的能力资源，
# 不能因为它们没有 resource_binding 就永远判为"未接线"。
_CAPABILITY_NODE_TYPES = frozenset({
    NodeType.TASK, NodeType.LLM, NodeType.AGENT, NodeType.MULTI_AGENT,
    NodeType.TOOL, NodeType.KNOWLEDGE_RETRIEVAL,
})


def _unwired(scope: Sequence[WorkflowNode], wired_ids: set[str]) -> list[str]:
    declared = [node.node_id for node in scope
                if (spec := node_spec(node.type)) is not None
                and spec.execution_support is ExecutionSupport.DECLARED
                and node.type in _CAPABILITY_NODE_TYPES]
    return [node_id for node_id in declared if node_id not in wired_ids]


def _wiring_warnings(definition: WorkflowDefinition) -> tuple[list[Issue], int]:
    """按作用域统计未接线节点：主画布与每个模块各自只警告自己范围内的节点。"""

    warnings: list[Issue] = []
    total = 0
    scopes: list[tuple[str, Sequence[WorkflowNode], set[str]]] = [
        ("/nodes", definition.nodes, {binding.node_id for binding in definition.resource_bindings}),
    ]
    for index, module in enumerate(definition.modules):
        scopes.append((f"/modules/{index}", module.nodes,
                       {binding.node_id for binding in module.resource_bindings}))
    for path, nodes, wired_ids in scopes:
        unwired = _unwired(nodes, wired_ids)
        if not unwired:
            continue
        total += len(unwired)
        warnings.append(_issue(IssueCode.EXECUTOR_NOT_WIRED,
                               f"{len(unwired)} 个节点尚未绑定能力引用，只能作为草稿保存",
                               path=path, task_ids=unwired,
                               suggestion="先挂载已登记的模型、工具或 Agent 能力",
                               severity=IssueSeverity.WARNING))
    return warnings, total


def _module_issues(definition: WorkflowDefinition,
                   input_ids: set[str],
                   capabilities: CapabilityRegistry | None) -> tuple[list[Issue], list[Issue]]:
    """模块引用、嵌套与模块内部图；模块只允许一层，避免一次展开成上百个节点。"""

    structural: list[Issue] = []
    warnings: list[Issue] = []

    module_ids = {module.module_id for module in definition.modules}
    referenced = {node.config.module_id for node in definition.nodes
                  if node.type in (NodeType.SUBFLOW, NodeType.LOOP)}
    missing = sorted(referenced - module_ids)
    if missing:
        structural.append(_issue(IssueCode.MODULE_REF_MISSING,
                                 f"模块节点引用了不存在的模块：{', '.join(missing)}",
                                 path="/nodes", task_ids=missing,
                                 suggestion="在 modules 中补回对应模块，或删除该模块节点"))
    unused = sorted(module_ids - referenced)
    if unused:
        warnings.append(_issue(IssueCode.UNREFERENCED_MODULE,
                               f"以下模块没有入口节点，画布上不可达：{', '.join(unused)}",
                               path="/modules", task_ids=unused,
                               suggestion="在主画布放一个模块节点指向它，或删除该模块",
                               severity=IssueSeverity.WARNING))

    for index, module in enumerate(definition.modules):
        scope_issues, scope_warnings = _module_scope_issues(module, index, input_ids, capabilities)
        structural.extend(scope_issues)
        warnings.extend(scope_warnings)
    return structural, warnings


def _module_scope_issues(module: WorkflowModule, index: int, input_ids: set[str],
                         capabilities: CapabilityRegistry | None) -> tuple[list[Issue], list[Issue]]:
    prefix = f"/modules/{index}"
    issues: list[Issue] = []
    warnings: list[Issue] = []
    nested = [node.node_id for node in module.nodes
              if node.type in (NodeType.SUBFLOW, NodeType.LOOP)]
    if nested:
        issues.append(_issue(IssueCode.MODULE_NESTED,
                             f"模块 {module.module_id} 内又引用了模块：{', '.join(nested)}",
                             path=f"{prefix}/nodes", task_ids=nested,
                             suggestion="模块只支持一层，把循环体或子模块直接放进当前模块"))

    edge_issues, adjacency = _edge_issues(module.nodes, module.edges, prefix)
    issues.extend(edge_issues)
    issues.extend(_topology_issues(module.nodes, adjacency, prefix))
    issues.extend(_branch_issues(module.nodes, module.edges, prefix))
    issues.extend(_branch_merge_issues(module.nodes, module.edges, prefix))
    issues.extend(_config_issues(module.nodes, prefix, module.data_bindings, input_ids))
    issues.extend(_binding_issues(module.nodes, module.data_bindings, input_ids, prefix, module.edges))
    issues.extend(_input_coverage_issues(module.nodes, module.data_bindings, prefix))
    issues.extend(_type_issues(module.nodes, module.data_bindings, prefix))
    policy_errors, policy_warnings = _policy_issues(module.nodes, prefix)
    issues.extend(policy_errors)
    warnings.extend(policy_warnings)
    issues.extend(_resource_binding_issues(module.nodes, module.resource_bindings, capabilities, prefix))
    return issues, warnings


def validate_workflow(definition: WorkflowDefinition, requirement_ids: Sequence[str] = (), *,
                      capabilities: CapabilityRegistry | None = None,
                      executor_available: bool = False) -> WorkflowValidationReport:
    """返回结构、配置、执行三态与结构化缺陷；不修改输入定义。

    `executor_available` 显式表达第三部分是否已经接入真实执行器。P1 默认 False：
    即使能力引用齐全，带 declared 节点的工作流也只能是草稿。
    """

    structural: list[Issue] = []
    config: list[Issue] = []

    edge_issues, adjacency = _edge_issues(definition.nodes, definition.edges)
    structural.extend(edge_issues)
    structural.extend(_topology_issues(definition.nodes, adjacency))
    structural.extend(_branch_issues(definition.nodes, definition.edges))
    structural.extend(_branch_merge_issues(definition.nodes, definition.edges))
    config.extend(_config_issues(
        definition.nodes, "", definition.data_bindings, {item.id for item in definition.inputs}
    ))
    config.extend(_binding_issues(definition.nodes, definition.data_bindings,
                                  {item.id for item in definition.inputs}, "", definition.edges))
    config.extend(_input_coverage_issues(definition.nodes, definition.data_bindings))
    config.extend(_type_issues(definition.nodes, definition.data_bindings))
    config.extend(_definition_policy_issues(definition.execution_policy or {}))
    structural.extend(_resource_binding_issues(definition.nodes, definition.resource_bindings, capabilities))

    policy_errors, policy_warnings = _policy_issues(definition.nodes)
    config.extend(policy_errors)

    module_structural, module_warnings = _module_issues(
        definition, {item.id for item in definition.inputs}, capabilities)
    structural.extend(module_structural)

    warnings, unwired_count = _wiring_warnings(definition)
    warnings = [*module_warnings, *warnings, *policy_warnings]

    covered: list[str] = []
    requirement_scopes: list[Sequence[WorkflowNode]] = [definition.nodes]
    requirement_scopes.extend(module.nodes for module in definition.modules)
    for nodes in requirement_scopes:
        for node in nodes:
            for requirement_id in node.requirement_refs:
                if requirement_id not in covered:
                    covered.append(requirement_id)
    uncovered = [item for item in requirement_ids if item not in covered]
    if uncovered:
        config.append(_issue(IssueCode.REQUIRED_UNCOVERED, f"以下需求没有对应节点：{', '.join(uncovered)}",
                             path="/nodes", suggestion="把需求挂到任务节点上，或回到讨论补充拆分"))

    errors = [*structural, *config]
    runnable = not errors and not unwired_count and (not _declared_count(definition) or executor_available)
    readiness = WorkflowReadiness(
        structure_valid=not structural,
        config_complete=not structural and not config,
        execution_ready=runnable,
    )
    return WorkflowValidationReport(
        valid=not errors,
        errors=errors,
        warnings=warnings,
        readiness=readiness,
        coverage=Coverage(covered_ids=covered, uncovered_ids=uncovered),
        rules_version=RULES_VERSION,
        input_hash=sha256_hex(definition.model_dump(mode="json", by_alias=True)),
    )


def _declared_count(definition: WorkflowDefinition) -> int:
    scopes: list[Sequence[WorkflowNode]] = [definition.nodes]
    scopes.extend(module.nodes for module in definition.modules)
    return sum(1 for nodes in scopes for node in nodes
               if (spec := node_spec(node.type)) is not None
               and spec.execution_support is ExecutionSupport.DECLARED)


__all__ = ["CONFIG_CODES", "STRUCTURAL_CODES", "validate_workflow"]


def describe(report: WorkflowValidationReport) -> str:
    """给日志与测试用的一行摘要。"""

    return canonical_json({
        "valid": report.valid,
        "structure": report.readiness.structure_valid,
        "config": report.readiness.config_complete,
        "execution": report.readiness.execution_ready,
        "errors": [item.code.value for item in report.errors],
        "warnings": [item.code.value for item in report.warnings],
    })
