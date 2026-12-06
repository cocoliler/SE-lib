"""执行器注册表（P5）：`executor_available` 只由配置驱动，不再写死 False。

本仓库不执行工作流；注册表只声明"第三部分能接哪些节点类型"。
默认无执行器，带 declared 节点的草稿/冻结版本仍不会被标记为可执行。
"""

from __future__ import annotations

from dataclasses import dataclass

from flowstudio_contracts.api import ExecutorRegistryDocument
from flowstudio_contracts.node_registry import ExecutionSupport, node_spec
from flowstudio_contracts.workflow_nodes import NodeType, WorkflowDefinition

from ..config import Settings, load_settings


@dataclass(frozen=True)
class ExecutorCapabilities:
    available: bool
    node_types: frozenset[NodeType]
    source: str

    def supports(self, definition: WorkflowDefinition) -> bool:
        """注册了执行器且覆盖定义里全部 declared 节点类型才允许执行就绪。"""
        if not self.available:
            return False
        scopes = [definition.nodes, *(module.nodes for module in definition.modules or [])]
        for nodes in scopes:
            for node in nodes:
                spec = node_spec(node.type)
                if spec is not None and spec.execution_support is ExecutionSupport.DECLARED \
                        and node.type not in self.node_types:
                    return False
        return True

    def document(self) -> ExecutorRegistryDocument:
        return ExecutorRegistryDocument(
            available=self.available,
            node_types=sorted(self.node_types, key=lambda item: item.value),
            source=self.source,
        )


def executor_capabilities(settings: Settings | None = None) -> ExecutorCapabilities:
    settings = settings or load_settings()
    if not settings.executor_available:
        return ExecutorCapabilities(False, frozenset(), "none")
    types: set[NodeType] = set()
    for value in settings.executor_node_types:
        try:
            types.add(NodeType(value))
        except ValueError:
            continue
    if not types:
        return ExecutorCapabilities(False, frozenset(), "none")
    return ExecutorCapabilities(True, frozenset(types), "configuration")
