"""补丁建议引擎：模型按自然语言反馈产出操作序列，最多修复一次。

与草案引擎同一条纪律：模型只产出操作，合法性由服务端重放与确定性校验器决定；
本模块只做"调用 + 解析 + 引用存在性检查 + 最多一次修复"。没有密钥返回
`MODEL_AUTH`，不伪造操作序列。
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

from flowstudio_contracts import RunError, RunFailureCode
from flowstudio_contracts.api import (
    AddNodeOperation,
    BindOperation,
    ConnectOperation,
    DisconnectOperation,
    ExpandNodeOperation,
    RemoveNodeOperation,
    RenameNodeOperation,
    ReplaceNodeOperation,
    UnbindOperation,
    UpdateNodeOperation,
    WorkflowPatch,
    WorkflowPatchOperation,
)
from flowstudio_contracts.node_registry import node_spec
from flowstudio_contracts.constants import MAX_OUTPUT_TOKENS, PLANNING_REQUEST_TIMEOUT_SECONDS
from flowstudio_contracts.workflow_nodes import WorkflowDefinition
from flowstudio_pm.providers.deepseek import DeepSeekProvider
from flowstudio_pm.types import ProviderFailure, ProviderFailureKind
from flowstudio_pm.workflow_patch_prompt import build_messages, repair_message

from .base import WorkflowPatchSuggestionOutcome

_FENCE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.IGNORECASE)
_FAILURE_CODES = {
    ProviderFailureKind.AUTH: RunFailureCode.MODEL_AUTH,
    ProviderFailureKind.RATE_LIMIT: RunFailureCode.MODEL_RATE_LIMITED,
    ProviderFailureKind.TIMEOUT: RunFailureCode.MODEL_TIMEOUT,
    ProviderFailureKind.NETWORK: RunFailureCode.MODEL_NETWORK,
    ProviderFailureKind.TRANSIENT_SERVER: RunFailureCode.MODEL_NETWORK,
    ProviderFailureKind.INVALID_RESPONSE: RunFailureCode.MODEL_SCHEMA,
}


def _strip_fences(content: str) -> str:
    return _FENCE.sub("", content.strip()).strip()


def parse_patch_payload(content: str, workflow_id: str) -> WorkflowPatch:
    payload = json.loads(_strip_fences(content))
    if not isinstance(payload, dict):
        raise ValueError("模型输出必须是 JSON 对象")
    operations = payload.get("operations")
    if not isinstance(operations, list) or not operations:
        raise ValueError("operations 必须是非空数组")
    return WorkflowPatch.model_validate({
        "workflow_id": workflow_id,
        "expected_revision": 1,  # 占位；服务端会覆盖为草稿当前版本
        "operations": operations,
        "rationale": payload.get("rationale"),
    })


def _summary_of(definition: WorkflowDefinition) -> dict[str, Any]:
    """构造发给模型的定义摘要：只含 ID、端口与绑定引用，不含配置正文。"""

    def node_brief(node: Any) -> dict[str, Any]:
        return {
            "node_id": node.node_id,
            "type": node.type.value,
            "name": node.name,
            "input_ports": [item.port for item in node.inputs or []],
            "output_ports": [item.port for item in node.outputs or []],
        }

    scopes: list[dict[str, Any]] = [
        {"scope": "main", "nodes": [node_brief(node) for node in definition.nodes],
         "edges": [edge.model_dump(mode="json") for edge in definition.edges]},
    ]
    for module in definition.modules or []:
        scopes.append({
            "scope": f"module:{module.module_id}",
            "nodes": [node_brief(node) for node in module.nodes],
            "edges": [edge.model_dump(mode="json") for edge in module.edges],
        })
    return {
        "workflow_type": definition.workflow_type.value,
        "inputs": [
            {"id": str(item.id), "required": bool(item.required)}
            for item in definition.inputs
        ],
        "scopes": scopes,
        "modules": [module.module_id for module in definition.modules or []],
        "data_bindings": [
            {"binding_id": binding.binding_id,
             "source": binding.source.model_dump(mode="json"),
             "target": binding.target.model_dump(mode="json")}
            for binding in definition.data_bindings
        ],
        "resource_bindings": [
            {"binding_id": binding.binding_id, "node_id": binding.node_id,
             "kind": binding.kind, "ref": binding.ref}
            for binding in definition.resource_bindings
        ],
    }


def _touched_nodes(op: WorkflowPatchOperation, definition: WorkflowDefinition) -> list[str]:
    """返回该操作会影响的节点 ID；用于锁定检查。"""
    if isinstance(op, ConnectOperation | DisconnectOperation):
        return [op.edge.source_node_id, op.edge.target_node_id]
    if isinstance(op, RemoveNodeOperation | UpdateNodeOperation | RenameNodeOperation
                 | ReplaceNodeOperation | ExpandNodeOperation):
        return [op.node_id]
    if isinstance(op, BindOperation):
        binding = op.binding
        if hasattr(binding, "node_id"):
            return [binding.node_id]
        touched = [binding.target.node_id]
        if binding.source.kind == "node_output":
            touched.append(binding.source.node_id)
        return touched
    if isinstance(op, UnbindOperation):
        scope = str(op.scope)
        bindings: list[Any] = (
            list(definition.data_bindings) if scope == "main"
            else next((list(module.data_bindings)
                       for module in definition.modules or []
                       if f"module:{module.module_id}" == scope), [])
        )
        if scope != "main":
            bindings += next((list(module.resource_bindings)
                              for module in definition.modules or []
                              if f"module:{module.module_id}" == scope), [])
        else:
            bindings += list(definition.resource_bindings)
        for binding in bindings:
            if binding.binding_id != op.binding_id:
                continue
            if hasattr(binding, "node_id"):
                return [binding.node_id]
            touched = [binding.target.node_id]
            if binding.source.kind == "node_output":
                touched.append(binding.source.node_id)
            return touched
        return []
    return []


def _validate_suggestion(definition: WorkflowDefinition,
                         operations: list[WorkflowPatchOperation]) -> list[str]:
    """引用存在性检查：ID、端口、重复边、自连、删除连带、新 ID 规则。"""

    errors: list[str] = []
    nodes: dict[tuple[str, str], tuple[set[str], set[str]]] = {}
    locked_nodes: set[tuple[str, str]] = set()
    edges_by_scope: dict[str, set[tuple[str, str, str, str]]] = {}
    data_bindings_by_scope: dict[str, set[str]] = {}
    resource_bindings_by_scope: dict[str, set[str]] = {}
    bound_nodes_by_scope: dict[str, set[str]] = {}

    def register(scope: str, scope_nodes: list[Any], scope_edges: list[Any],
                 scope_data: list[Any], scope_resource: list[Any]) -> None:
        for node in scope_nodes:
            nodes[(scope, node.node_id)] = (
                {item.port for item in node.inputs or []},
                {item.port for item in node.outputs or []},
            )
            if getattr(node, "locked", False):
                locked_nodes.add((scope, node.node_id))
        edges_by_scope[scope] = {
            (edge.source_node_id, edge.source_port, edge.target_node_id, edge.target_port)
            for edge in scope_edges
        }
        data_bindings_by_scope[scope] = {binding.binding_id for binding in scope_data}
        resource_bindings_by_scope[scope] = {binding.binding_id for binding in scope_resource}
        bound_nodes_by_scope[scope] = {binding.node_id for binding in scope_resource}

    register("main", list(definition.nodes), list(definition.edges),
             list(definition.data_bindings), list(definition.resource_bindings))
    for module in definition.modules or []:
        register(f"module:{module.module_id}", list(module.nodes), list(module.edges),
                 list(module.data_bindings), list(module.resource_bindings))

    used_ids = {key[1] for key in nodes} | {
        binding_id for scope_bindings in (data_bindings_by_scope, resource_bindings_by_scope)
        for bindings in scope_bindings.values() for binding_id in bindings
    }
    new_ids: set[str] = set()

    def require_new(binding_id: str, where: str) -> bool:
        if not binding_id.startswith("gen-"):
            errors.append(f"{where}: 新 ID {binding_id} 必须以 gen- 开头")
            return False
        if binding_id in used_ids or binding_id in new_ids:
            errors.append(f"{where}: 新 ID {binding_id} 与既有 ID 冲突")
            return False
        new_ids.add(binding_id)
        return True

    for index, op in enumerate(operations):
        where = f"/operations/{index}"
        scope = str(op.scope)
        if scope not in edges_by_scope:
            errors.append(f"{where}: 未知作用域 {scope}")
            continue

        # 锁定节点不可改动：先拦截再校验其它细节，避免模型收到一堆无关错误。
        touched = _touched_nodes(op, definition)
        blocked = sorted({node_id for node_id in touched
                          if (scope, node_id) in locked_nodes})
        if blocked:
            errors.append(f"{where}: 节点 {blocked[0]} 已锁定，不能修改；请改用其他节点")
            continue

        if isinstance(op, ConnectOperation | DisconnectOperation):
            edge = op.edge
            if (scope, edge.source_node_id) not in nodes:
                errors.append(f"{where}: 引用不存在的节点 {edge.source_node_id}")
                continue
            if (scope, edge.target_node_id) not in nodes:
                errors.append(f"{where}: 引用不存在的节点 {edge.target_node_id}")
                continue
            _, out_ports = nodes[(scope, edge.source_node_id)]
            in_ports, _ = nodes[(scope, edge.target_node_id)]
            if edge.source_port not in out_ports:
                errors.append(f"{where}: 节点 {edge.source_node_id} 没有输出端口 {edge.source_port}")
            if edge.target_port not in in_ports:
                errors.append(f"{where}: 节点 {edge.target_node_id} 没有输入端口 {edge.target_port}")
            if edge.source_node_id == edge.target_node_id:
                errors.append(f"{where}: 禁止自连 {edge.source_node_id}")
            key = (edge.source_node_id, edge.source_port, edge.target_node_id, edge.target_port)
            if isinstance(op, ConnectOperation):
                if key in edges_by_scope[scope]:
                    errors.append(f"{where}: 重复边 {key[0]}->{key[2]}")
                else:
                    edges_by_scope[scope].add(key)
            else:
                if key not in edges_by_scope[scope]:
                    errors.append(f"{where}: 要断开的边不存在 {key[0]}->{key[2]}")
                else:
                    edges_by_scope[scope].discard(key)

        elif isinstance(op, RemoveNodeOperation):
            if (scope, op.node_id) not in nodes:
                errors.append(f"{where}: remove_node 引用不存在的节点 {op.node_id}")
                continue
            adjacent = {key for key in edges_by_scope[scope]
                        if key[0] == op.node_id or key[2] == op.node_id}
            declared = {(edge.source_node_id, edge.source_port, edge.target_node_id,
                         edge.target_port) for edge in op.edges}
            missing = adjacent - declared
            extra = declared - adjacent
            if missing:
                errors.append(f"{where}: remove_node 漏列 {len(missing)} 条相邻边")
            if extra:
                errors.append(f"{where}: remove_node 多列 {len(extra)} 条不相邻的边")
            related = {binding_id for binding_id in data_bindings_by_scope[scope]
                       if _binding_touches(definition, binding_id, op.node_id)}
            declared_bindings = set(op.bindings)
            still_missing = related - declared_bindings
            if still_missing:
                errors.append(f"{where}: remove_node 漏列 {len(still_missing)} 条相关数据绑定")
            unknown = declared_bindings - data_bindings_by_scope[scope]
            if unknown:
                errors.append(f"{where}: remove_node 列出了不存在的绑定 {sorted(unknown)[0]}")
            data_bindings_by_scope[scope] -= declared_bindings
            edges_by_scope[scope] -= adjacent
            nodes.pop((scope, op.node_id), None)

        elif isinstance(op, AddNodeOperation):
            node = op.node
            if (scope, node.node_id) in nodes or node.node_id in new_ids:
                errors.append(f"{where}: 新节点 ID {node.node_id} 与既有节点冲突")
            elif not require_new(node.node_id, where):
                pass
            else:
                nodes[(scope, node.node_id)] = (
                    {item.port for item in node.inputs or []},
                    {item.port for item in node.outputs or []},
                )

        elif isinstance(op, UpdateNodeOperation | RenameNodeOperation):
            if (scope, op.node_id) not in nodes:
                errors.append(f"{where}: 引用不存在的节点 {op.node_id}")

        elif isinstance(op, ReplaceNodeOperation):
            if (scope, op.node_id) not in nodes:
                errors.append(f"{where}: 引用不存在的节点 {op.node_id}")
            elif node_spec(op.node_type) is None:
                errors.append(f"{where}: 节点类型未注册 {op.node_type}")

        elif isinstance(op, ExpandNodeOperation):
            if scope != "main":
                errors.append(f"{where}: 只能在 main 作用域展开模块")
            elif (scope, op.node_id) not in nodes:
                errors.append(f"{where}: 引用不存在的节点 {op.node_id}")
            module_ids = {module.module_id for module in definition.modules or []}
            if op.module.module_id in module_ids or op.module.module_id in new_ids:
                errors.append(f"{where}: 模块 id {op.module.module_id} 已存在")
            else:
                new_ids.add(op.module.module_id)

        elif isinstance(op, BindOperation):
            binding = op.binding
            registry = (resource_bindings_by_scope if hasattr(binding, "node_id")
                        else data_bindings_by_scope)
            if not require_new(binding.binding_id, where):
                continue
            registry[scope].add(binding.binding_id)
            if hasattr(binding, "node_id") and (scope, binding.node_id) not in nodes:
                errors.append(f"{where}: 资源绑定引用不存在的节点 {binding.node_id}")

        elif isinstance(op, UnbindOperation):
            registry = (resource_bindings_by_scope if op.binding_kind == "resource"
                        else data_bindings_by_scope)
            if op.binding_id not in registry[scope]:
                errors.append(f"{where}: 要解绑的绑定 {op.binding_id} 不存在")
            else:
                registry[scope].discard(op.binding_id)

    return errors


def _binding_touches(definition: WorkflowDefinition, binding_id: str, node_id: str) -> bool:
    for binding in definition.data_bindings:
        if binding.binding_id != binding_id:
            continue
        if binding.target.node_id == node_id:
            return True
        source = binding.source
        if getattr(source, "kind", "") == "node_output" and source.node_id == node_id:
            return True
    return False


class WorkflowPatchEngineMixin:
    """挂在 `DefaultWorkflowPlanEngine` 上，复用同一个 provider 配置与密钥。"""

    def suggest_patch(
        self,
        *,
        definition: WorkflowDefinition,
        instruction: str,
        timeout_seconds: float,
    ) -> WorkflowPatchSuggestionOutcome:
        return asyncio.run(self._real_suggest(
            definition=definition, instruction=instruction, timeout_seconds=timeout_seconds,
        ))

    async def _real_suggest(
        self,
        *,
        definition: WorkflowDefinition,
        instruction: str,
        timeout_seconds: float,
    ) -> WorkflowPatchSuggestionOutcome:
        if not self._api_key:
            return WorkflowPatchSuggestionOutcome(
                error=RunError(
                    code=RunFailureCode.MODEL_AUTH,
                    message="后端未配置 DEEPSEEK_API_KEY，无法生成补丁建议。",
                    retryable=False,
                )
            )
        try:
            provider = DeepSeekProvider(api_key=self._api_key, allowed_models=self._models)
        except ValueError as exc:
            return WorkflowPatchSuggestionOutcome(
                error=RunError(code=RunFailureCode.MODEL_AUTH, message=str(exc), retryable=False)
            )

        messages = build_messages(_summary_of(definition), instruction)
        bounded = min(timeout_seconds, PLANNING_REQUEST_TIMEOUT_SECONDS)
        last_error = "模型输出不符合操作序列契约"
        async with provider:
            for attempt in range(2):
                try:
                    response = await provider.complete_json(
                        messages=messages,
                        model=self._default_model,
                        max_tokens=MAX_OUTPUT_TOKENS,
                        timeout_seconds=bounded,
                    )
                except ProviderFailure as failure:
                    return WorkflowPatchSuggestionOutcome(
                        error=RunError(code=_FAILURE_CODES[failure.kind], message=str(failure),
                                       retryable=False)
                    )
                content = response.content or ""
                try:
                    patch = parse_patch_payload(content, str(definition.workflow_id))
                    errors = _validate_suggestion(definition, list(patch.operations))
                    if errors:
                        last_error = "；".join(errors[:8])
                        raise ValueError(last_error)
                    return WorkflowPatchSuggestionOutcome(patch=patch)
                except (ValueError, TypeError) as exc:
                    last_error = str(exc)
                    if attempt == 0:
                        messages = [*messages, repair_message(last_error)]
        return WorkflowPatchSuggestionOutcome(
            error=RunError(code=RunFailureCode.MODEL_SCHEMA, message=last_error, retryable=False)
        )
