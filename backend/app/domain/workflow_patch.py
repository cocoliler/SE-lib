"""工作流局部修改（P4）：在内存副本上重放操作序列。

不变量：
- 每个操作独立校验，失败只把它自己记成 `PATCH_OPERATION_FAILED`，不中断其余操作；
- 无论操作是否失败，应用前都跑一次全量校验；只要有错误就整体不落库；
- `locked_fields` 是本次 patch 声明的受保护字段，覆盖时返回 `PATCH_LOCKED_FIELD`；
- `remove_node` 必须显式列出相邻边与绑定，避免静默破坏引用；
- 本模块只操作传入的定义，不访问数据库。

字段锁按本次请求生效；锁定状态本身尚未持久化（见 CURRENT_STATE 的 P4 边界）。
"""

from __future__ import annotations

from dataclasses import dataclass

from flowstudio_contracts.api import (
    AddNodeOperation,
    BindOperation,
    ConnectOperation,
    DisconnectOperation,
    ExpandNodeOperation,
    PatchLockedField,
    RemoveNodeOperation,
    RenameNodeOperation,
    ReplaceNodeOperation,
    UnbindOperation,
    UpdateNodeOperation,
    WorkflowPatch,
    WorkflowPatchPreview,
    WorkflowPatchSummary,
)
from flowstudio_contracts.codes import IssueCode
from flowstudio_contracts.node_registry import CapabilityRegistry, node_spec
from flowstudio_contracts.validation import Issue
from flowstudio_contracts.workflow_nodes import (
    NODE_MODELS,
    ControlEdge,
    DataBinding,
    ResourceBinding,
    WorkflowDefinition,
    WorkflowNode,
    WorkflowValidationReport,
)

from ..errors import make_issue
from .workflow_validation import validate_workflow

_SCOPE_PREFIX = "module:"


class _Rejected(Exception):
    """单个操作失败；由调用方转成 Issue 后继续重放后续操作。"""

    def __init__(self, issue: Issue) -> None:
        super().__init__(issue.message)
        self.issue = issue


def _reject(code: IssueCode, path: str, message: str, suggestion: str = "") -> None:
    raise _Rejected(make_issue(code, path, message, suggestion))


def _edge_key(edge: ControlEdge) -> tuple[str, str, str, str]:
    return (edge.source_node_id, edge.source_port, edge.target_node_id, edge.target_port)


def _scope(definition: WorkflowDefinition, scope: str) -> tuple[
    list[WorkflowNode], list[ControlEdge], list[DataBinding], list[ResourceBinding]
]:
    """返回可原地修改的作用域列表；作用域不存在时拒绝该操作。"""
    if scope == "main":
        return definition.nodes, definition.edges, definition.data_bindings, definition.resource_bindings
    if scope.startswith(_SCOPE_PREFIX):
        for module in definition.modules or []:
            if module.module_id == scope[len(_SCOPE_PREFIX):]:
                return module.nodes, module.edges, module.data_bindings, module.resource_bindings
    _reject(IssueCode.PATCH_OPERATION_FAILED, "/scope", f"作用域不存在：{scope}", "使用 main 或 module:{id}")


def _find_node(nodes: list[WorkflowNode], node_id: str, path: str) -> int:
    for index, node in enumerate(nodes):
        if node.node_id == node_id:
            return index
    _reject(IssueCode.PATCH_OPERATION_FAILED, path, f"节点不存在：{node_id}", "先确认节点 id 与作用域")


def _locked(patch: WorkflowPatch, scope: str, node_id: str, field: str) -> bool:
    return any(
        item.scope == scope and item.node_id == node_id and item.field == field
        for item in patch.locked_fields
    )


def _node_locked(node: WorkflowNode) -> bool:
    """节点自身被锁定时，任何改动它的操作都要拒绝。"""
    return bool(getattr(node, "locked", False))


def _field_locked(node: WorkflowNode, field: str) -> bool:
    """节点持久化的字段锁：`name`、`config` 或 `config.<key>`。"""

    locked = getattr(node, "locked_fields", None) or []
    if field in locked:
        return True
    return field.startswith("config.") and "config" in locked


def _port_names(node: WorkflowNode, side: str) -> set[str]:
    declared = getattr(node, side, None) or []
    names = {port.port for port in declared}
    if names:
        return names
    spec = node_spec(node.type)
    if spec is None:
        return set()
    return set(getattr(spec, "input_ports" if side == "inputs" else "output_ports"))


def _apply(definition: WorkflowDefinition, patch: WorkflowPatch, operation, index: str) -> None:
    """应用单个操作；所有失败都通过 `_reject` 抛 `_Rejected`。"""
    scope = operation.scope
    nodes, edges, data_bindings, resource_bindings = _scope(definition, scope)
    path = "/operations/" + index

    if isinstance(operation, AddNodeOperation):
        node = operation.node
        if any(item.node_id == node.node_id for item in nodes):
            _reject(IssueCode.DUPLICATE_ID, path + "/node/node_id",
                    f"节点 id 已存在：{node.node_id}", "换一个 node_id")
        if node_spec(node.type) is None:
            _reject(IssueCode.UNKNOWN_NODE_TYPE, path + "/node/type",
                    f"节点类型未注册：{node.type}", "从节点注册表选择类型")
        nodes.append(node.model_copy(deep=True))
        return

    if isinstance(operation, UpdateNodeOperation):
        position = _find_node(nodes, operation.node_id, path + "/node_id")
        node = nodes[position]
        if _node_locked(node):
            _reject(IssueCode.PATCH_LOCKED_FIELD, path + "/node_id",
                    f"{node.node_id} 已锁定，不能修改配置", "先解锁该节点")
        if operation.name is not None and (
            _locked(patch, scope, node.node_id, "name") or _field_locked(node, "name")
        ):
            _reject(IssueCode.PATCH_LOCKED_FIELD, path + "/name",
                    f"{node.node_id}.name 已被锁定", "移除锁定后再修改")
        if operation.config is not None:
            if _locked(patch, scope, node.node_id, "config") or _field_locked(node, "config"):
                _reject(IssueCode.PATCH_LOCKED_FIELD, path + "/config",
                        f"{node.node_id}.config 已被锁定", "移除锁定后再修改")
            for key in operation.config:
                if _locked(patch, scope, node.node_id, "config." + key) \
                        or _field_locked(node, "config." + key):
                    _reject(IssueCode.PATCH_LOCKED_FIELD, path + "/config/" + key,
                            f"{node.node_id}.config.{key} 已被锁定", "移除锁定后再修改")
        payload = node.model_dump(mode="json")
        if operation.name is not None:
            payload["name"] = operation.name
        if operation.config is not None:
            payload["config"] = {**payload["config"], **operation.config}
        try:
            nodes[position] = NODE_MODELS[node.type].model_validate(payload)
        except ValueError as exc:
            _reject(IssueCode.INVALID_NODE_CONFIG, path + "/config",
                    f"{node.node_id} 的配置不合法：{exc}", "按节点注册的 config_schema 填写")
        return

    if isinstance(operation, RenameNodeOperation):
        position = _find_node(nodes, operation.node_id, path + "/node_id")
        if _node_locked(nodes[position]):
            _reject(IssueCode.PATCH_LOCKED_FIELD, path + "/node_id",
                    f"{operation.node_id} 已锁定，不能改名", "先解锁该节点")
        if _locked(patch, scope, operation.node_id, "name") \
                or _field_locked(nodes[position], "name"):
            _reject(IssueCode.PATCH_LOCKED_FIELD, path + "/name",
                    f"{operation.node_id}.name 已被锁定", "移除锁定后再修改")
        nodes[position] = nodes[position].model_copy(update={"name": operation.name})
        return

    if isinstance(operation, RemoveNodeOperation):
        position = _find_node(nodes, operation.node_id, path + "/node_id")
        node = nodes[position]
        if _node_locked(node):
            _reject(IssueCode.PATCH_LOCKED_FIELD, path + "/node_id",
                    f"{node.node_id} 已锁定，不能删除", "先解锁该节点")
        if node.locked_fields or any(
            item.scope == scope and item.node_id == node.node_id
            for item in patch.locked_fields
        ):
            _reject(IssueCode.PATCH_LOCKED_FIELD, path + "/node_id",
                    f"{node.node_id} 有锁定字段，不能删除", "先移除该节点的锁定")
        incident_edges = {
            _edge_key(edge) for edge in edges
            if node.node_id in (edge.source_node_id, edge.target_node_id)
        }
        supplied_edges = {_edge_key(edge) for edge in operation.edges}
        if incident_edges != supplied_edges:
            missing = len(incident_edges - supplied_edges)
            extra = len(supplied_edges - incident_edges)
            _reject(IssueCode.PATCH_OPERATION_FAILED, path + "/edges",
                    f"连带边不匹配：漏列 {missing} 条、多列 {extra} 条",
                    "列出该节点全部相邻边；没有相邻边则传空数组")
        incident_bindings = {
            item.binding_id for item in data_bindings
            if item.target.node_id == node.node_id
            or (item.source.kind == "node_output" and item.source.node_id == node.node_id)
        } | {item.binding_id for item in resource_bindings if item.node_id == node.node_id}
        supplied_bindings = set(operation.bindings)
        if incident_bindings != supplied_bindings:
            _reject(IssueCode.PATCH_OPERATION_FAILED, path + "/bindings",
                    f"连带绑定不匹配：漏列 {len(incident_bindings - supplied_bindings)} 条、"
                    f"多列 {len(supplied_bindings - incident_bindings)} 条",
                    "列出该节点全部数据/资源绑定；没有则传空数组")
        nodes.pop(position)
        edges[:] = [edge for edge in edges if _edge_key(edge) not in supplied_edges]
        data_bindings[:] = [item for item in data_bindings if item.binding_id not in supplied_bindings]
        resource_bindings[:] = [item for item in resource_bindings if item.binding_id not in supplied_bindings]
        return

    if isinstance(operation, ReplaceNodeOperation):
        position = _find_node(nodes, operation.node_id, path + "/node_id")
        node = nodes[position]
        if _node_locked(node):
            _reject(IssueCode.PATCH_LOCKED_FIELD, path + "/node_id",
                    f"{node.node_id} 已锁定，不能更换类型", "先解锁该节点")
        if node.locked_fields or any(
            item.scope == scope and item.node_id == node.node_id
            for item in patch.locked_fields
        ):
            _reject(IssueCode.PATCH_LOCKED_FIELD, path + "/node_id",
                    f"{node.node_id} 有锁定字段，不能更换类型", "先移除该节点的锁定")
        spec = node_spec(operation.node_type)
        if spec is None:
            _reject(IssueCode.UNKNOWN_NODE_TYPE, path + "/node_type",
                    f"节点类型未注册：{operation.node_type}", "从节点注册表选择类型")
        payload = {
            "node_id": node.node_id,
            "type": operation.node_type,
            "name": node.name,
            "task_refs": [],
            "requirement_refs": [],
            "inputs": [{"port": port, "fields": []} for port in spec.input_ports],
            "outputs": [{"port": port, "fields": []} for port in spec.output_ports],
            "config": (operation.config if operation.config is not None
                       else dict(spec.default_config)),
        }
        try:
            nodes[position] = NODE_MODELS[operation.node_type].model_validate(payload)
        except ValueError as exc:
            _reject(IssueCode.INVALID_NODE_CONFIG, path + "/config",
                    f"{node.node_id} 换成 {operation.node_type} 后配置不合法：{exc}",
                    "按节点注册的 config_schema 填写")
        return

    if isinstance(operation, ExpandNodeOperation):
        if scope != "main":
            _reject(IssueCode.MODULE_NESTED, path + "/scope",
                    "只能在主画布展开模块（模块内部不允许再嵌模块）", "切到 main 作用域")
        position = _find_node(nodes, operation.node_id, path + "/node_id")
        node = nodes[position]
        if _node_locked(node):
            _reject(IssueCode.PATCH_LOCKED_FIELD, path + "/node_id",
                    f"{node.node_id} 已锁定，不能展开为模块", "先解锁该节点")
        if node.locked_fields or any(
            item.scope == scope and item.node_id == node.node_id
            for item in patch.locked_fields
        ):
            _reject(IssueCode.PATCH_LOCKED_FIELD, path + "/node_id",
                    f"{node.node_id} 有锁定字段，不能展开为模块", "先移除该节点的锁定")
        module = operation.module
        if any(item.module_id == module.module_id for item in (definition.modules or [])):
            _reject(IssueCode.DUPLICATE_ID, path + "/module/module_id",
                    f"模块 id 已存在：{module.module_id}", "换一个 module_id")
        if node.node_id == module.module_id:
            _reject(IssueCode.DUPLICATE_ID, path + "/module/module_id",
                    "模块 id 不能与被展开节点相同", "换一个 module_id")
        internal_ids = {item.node_id for item in module.nodes}
        if any(item.node_id in internal_ids for item in definition.nodes):
            _reject(IssueCode.DUPLICATE_ID, path + "/module/nodes",
                    "模块内部节点 id 与主画布冲突", "为模块内部节点使用独立 id")
        subflow_spec = node_spec("subflow")
        if subflow_spec is None:  # pragma: no cover - 注册表固定包含 subflow
            _reject(IssueCode.UNKNOWN_NODE_TYPE, path, "subflow 节点未注册", "")
        payload = {
            "node_id": node.node_id,
            "type": "subflow",
            "name": node.name,
            "task_refs": node.task_refs if hasattr(node, "task_refs") else [],
            "requirement_refs": [],
            "inputs": [{"port": port, "fields": []} for port in subflow_spec.input_ports],
            "outputs": [{"port": port, "fields": []} for port in subflow_spec.output_ports],
            "config": {"module_id": module.module_id, "name": module.name,
                       "summary": module.summary, "task_count": len(module.nodes)},
        }
        try:
            nodes[position] = NODE_MODELS["subflow"].model_validate(payload)
        except ValueError as exc:  # pragma: no cover - 上面的字段来自注册表
            _reject(IssueCode.INVALID_NODE_CONFIG, path, f"展开后的 subflow 节点不合法：{exc}", "")
        definition.modules = [*(definition.modules or []), module.model_copy(deep=True)]
        return

    if isinstance(operation, ConnectOperation):
        edge = operation.edge
        source = next((item for item in nodes if item.node_id == edge.source_node_id), None)
        target = next((item for item in nodes if item.node_id == edge.target_node_id), None)
        if source is None or target is None:
            _reject(IssueCode.EDGE_ENDPOINT_MISSING, path + "/edge", "连线端点不存在", "先添加端点节点")
        if source is None or target is None:  # pragma: no cover - 上面的分支已覆盖
            return
        if _node_locked(source) or _node_locked(target):
            locked_id = edge.source_node_id if _node_locked(source) else edge.target_node_id
            _reject(IssueCode.PATCH_LOCKED_FIELD, path + "/edge",
                    f"{locked_id} 已锁定，不能新增连线", "先解锁该节点")
        if edge.source_node_id == edge.target_node_id:
            _reject(IssueCode.SELF_EDGE, path + "/edge", "不能连接到自身", "换一个目标节点")
        if edge.source_port not in _port_names(source, "outputs"):
            _reject(IssueCode.EDGE_PORT_UNKNOWN, path + "/edge/source_port",
                    f"{source.node_id} 没有输出端口 {edge.source_port}", "改用注册表中的输出端口")
        if edge.target_port not in _port_names(target, "inputs"):
            _reject(IssueCode.EDGE_PORT_UNKNOWN, path + "/edge/target_port",
                    f"{target.node_id} 没有输入端口 {edge.target_port}", "改用注册表中的输入端口")
        if any(_edge_key(item) == _edge_key(edge) for item in edges):
            _reject(IssueCode.DUPLICATE_EDGE, path + "/edge", "这条连线已存在", "不要重复连接")
        edges.append(edge.model_copy(deep=True))
        return

    if isinstance(operation, DisconnectOperation):
        key = _edge_key(operation.edge)
        found = next((index for index, edge in enumerate(edges) if _edge_key(edge) == key), None)
        if found is None:
            _reject(IssueCode.PATCH_OPERATION_FAILED, path + "/edge", "待删除的连线不存在", "用当前定义的四元组定位连线")
        endpoints = [item for item in nodes
                     if item.node_id in (operation.edge.source_node_id,
                                         operation.edge.target_node_id)]
        blocked = next((item for item in endpoints if _node_locked(item)), None)
        if blocked is not None:
            _reject(IssueCode.PATCH_LOCKED_FIELD, path + "/edge",
                    f"{blocked.node_id} 已锁定，不能断开连线", "先解锁该节点")
        edges.pop(found)
        return

    if isinstance(operation, BindOperation):
        binding = operation.binding
        if any(
            item.binding_id == binding.binding_id for item in (*data_bindings, *resource_bindings)
        ):
            _reject(IssueCode.DUPLICATE_ID, path + "/binding/binding_id",
                    f"绑定 id 已存在：{binding.binding_id}", "换一个 binding_id")
        referenced = (
            [binding.target.node_id]
            if isinstance(binding, DataBinding) else [binding.node_id]
        )
        if isinstance(binding, DataBinding) and binding.source.kind == "node_output":
            referenced.append(binding.source.node_id)
        missing = [item for item in referenced if not any(node.node_id == item for node in nodes)]
        if missing:
            _reject(IssueCode.PATCH_OPERATION_FAILED, path + "/binding",
                    f"绑定引用了不存在的节点：{', '.join(missing)}", "先添加被绑定节点")
        locked = [item for item in referenced
                  if any(node.node_id == item and _node_locked(node) for node in nodes)]
        if locked:
            _reject(IssueCode.PATCH_LOCKED_FIELD, path + "/binding",
                    f"{sorted(set(locked))[0]} 已锁定，不能新增绑定", "先解锁该节点")
        (data_bindings if isinstance(binding, DataBinding) else resource_bindings).append(
            binding.model_copy(deep=True)
        )
        return

    if isinstance(operation, UnbindOperation):
        items = data_bindings if operation.binding_kind == "data" else resource_bindings
        found = next((index for index, item in enumerate(items)
                      if item.binding_id == operation.binding_id), None)
        if found is None:
            _reject(IssueCode.PATCH_OPERATION_FAILED, path + "/binding_id",
                    f"待删除的{operation.binding_kind}绑定不存在：{operation.binding_id}",
                    "确认绑定类别与 id")
        binding = items[found]
        bound_nodes = (
            [binding.target.node_id]
            if isinstance(binding, DataBinding) else [binding.node_id]
        )
        if isinstance(binding, DataBinding) and binding.source.kind == "node_output":
            bound_nodes.append(binding.source.node_id)
        locked = [item for item in bound_nodes
                  if any(node.node_id == item and _node_locked(node) for node in nodes)]
        if locked:
            _reject(IssueCode.PATCH_LOCKED_FIELD, path + "/binding_id",
                    f"{sorted(set(locked))[0]} 已锁定，不能解除绑定", "先解锁该节点")
        items.pop(found)
        return

    _reject(IssueCode.PATCH_OPERATION_FAILED, path, "未知操作类型", "从契约支持的操作集中选择")


@dataclass(frozen=True)
class PatchOutcome:
    """重放结果：`issues` 非空表示至少一个操作失败，不能应用。"""

    definition: WorkflowDefinition
    validation: WorkflowValidationReport
    issues: list[Issue]


def replay_patch(
    definition: WorkflowDefinition,
    patch: WorkflowPatch,
    requirement_ids: list[str],
    capabilities: CapabilityRegistry | None = None,
) -> PatchOutcome:
    """先在副本上重放，再做全量校验；原始定义不被修改。"""
    working = definition.model_copy(deep=True)
    issues: list[Issue] = []
    if str(working.workflow_id) != str(patch.workflow_id):
        issues.append(make_issue(
            IssueCode.SOURCE_MISMATCH, "/workflow_id", "补丁与目标工作流不一致",
            "使用草稿自己的 workflow_id",
        ))
    for index, operation in enumerate(patch.operations):
        try:
            _apply(working, patch, operation, str(index))
        except _Rejected as failure:
            issues.append(failure.issue)
    validation = validate_workflow(
        working, requirement_ids, capabilities=capabilities, executor_available=False
    )
    return PatchOutcome(working, validation, issues)


def _summary(definition: WorkflowDefinition, report: WorkflowValidationReport) -> WorkflowPatchSummary:
    return WorkflowPatchSummary(
        node_count=len(definition.nodes) + sum(len(item.nodes) for item in definition.modules or []),
        edge_count=len(definition.edges) + sum(len(item.edges) for item in definition.modules or []),
        module_count=len(definition.modules or []),
        data_binding_count=len(definition.data_bindings)
        + sum(len(item.data_bindings) for item in definition.modules or []),
        resource_binding_count=len(definition.resource_bindings)
        + sum(len(item.resource_bindings) for item in definition.modules or []),
        error_count=len(report.errors),
        warning_count=len(report.warnings),
    )


def _issue_key(issue: Issue) -> tuple[str, str, str]:
    return (str(issue.code), issue.path, issue.message)


def patch_preview(
    definition: WorkflowDefinition,
    patch: WorkflowPatch,
    requirement_ids: list[str],
    before: WorkflowValidationReport,
    capabilities: CapabilityRegistry | None = None,
) -> WorkflowPatchPreview:
    """差异预览：操作失败也返回，但 `issues_added` 会包含失败原因。"""
    outcome = replay_patch(definition, patch, requirement_ids, capabilities)
    old = {(str(issue.code), issue.path, issue.message): issue
           for issue in (*before.errors, *before.warnings)}
    new = {(str(issue.code), issue.path, issue.message): issue
           for issue in (*outcome.validation.errors, *outcome.validation.warnings)}
    for issue in outcome.issues:
        new[_issue_key(issue)] = issue
    return WorkflowPatchPreview(
        workflow_id=patch.workflow_id,
        before=_summary(definition, before),
        after=_summary(outcome.definition, outcome.validation),
        issues_added=[new[key] for key in sorted(set(new) - set(old))],
        issues_removed=[old[key] for key in sorted(set(old) - set(new))],
    )
