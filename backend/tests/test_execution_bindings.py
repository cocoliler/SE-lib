"""运行期变量池与执行器注册表验收（P5）。"""

from __future__ import annotations

import support  # noqa: F401  先完成路径引导

import unittest
from pathlib import Path
from uuid import uuid4

from flowstudio_contracts.workflow_nodes import (
    ConstantSource,
    DataBinding,
    DataTarget,
    EndConfig,
    EndNode,
    Port,
    StartConfig,
    StartNode,
    WorkflowDefinition,
    WorkflowInput,
    WorkflowInputSource,
)

from app.config import Settings
from app.domain.execution_bindings import (
    UnresolvedReference,
    check_runtime_bindings,
    resolve_runtime_bindings,
)
from app.domain.executor_registry import executor_capabilities


def workflow(*, with_binding: bool = False) -> WorkflowDefinition:
    nodes = [
        StartNode(node_id="start", name="开始", config=StartConfig(), outputs=[Port(port="out")]),
        EndNode(node_id="end", name="结束", config=EndConfig(), inputs=[Port(port="in", fields=["REQ"])]),
    ]
    bindings = []
    if with_binding:
        bindings.append(DataBinding(
            binding_id="b1",
            source=WorkflowInputSource(input_id="REQ"),
            target=DataTarget(node_id="end", field="REQ"),
        ))
    return WorkflowDefinition(
        workflow_id=uuid4(),
        workflow_type="software_development",
        nodes=nodes,
        edges=[],
        data_bindings=bindings,
        inputs=[WorkflowInput(id="REQ", name="需求", kind="spec_revision")],
    )


class RuntimeBindingsTests(unittest.TestCase):
    def test_missing_workflow_input_is_reported(self) -> None:
        with self.assertRaises(UnresolvedReference) as caught:
            check_runtime_bindings(workflow(with_binding=True), {})
        self.assertIn("REQ", caught.exception.message)
        self.assertIn("input_id", caught.exception.path)

    def test_check_and_resolve_with_provided_input(self) -> None:
        doc = workflow(with_binding=True)
        check_runtime_bindings(doc, {"REQ": "规格内容"})
        pool = resolve_runtime_bindings(doc, {"REQ": "规格内容"}, {})
        self.assertEqual(pool["end.REQ"], "规格内容")

    def test_constant_and_node_output_sources(self) -> None:
        doc = workflow()
        doc.data_bindings = [
            DataBinding(binding_id="c1", source=ConstantSource(kind="constant", value="固定"),
                        target=DataTarget(node_id="end", field="REQ")),
        ]
        doc.inputs = []
        pool = resolve_runtime_bindings(doc, {}, {})
        self.assertEqual(pool["end.REQ"], "固定")

        doc.data_bindings = [
            DataBinding(binding_id="n1",
                        source={"kind": "node_output", "node_id": "start", "field": "out"},
                        target=DataTarget(node_id="end", field="REQ")),
        ]
        self.assertEqual(resolve_runtime_bindings(doc, {}, {"start": {"out": 42}})["end.REQ"], 42)
        with self.assertRaises(UnresolvedReference):
            resolve_runtime_bindings(doc, {}, {})


class ExecutorRegistryTests(unittest.TestCase):
    def test_default_registry_is_unavailable(self) -> None:
        settings = Settings(data_dir=Path("."), database_url="sqlite://")
        registry = executor_capabilities(settings)
        self.assertFalse(registry.available)
        self.assertFalse(registry.supports(workflow()))

    def test_registry_is_driven_by_configuration(self) -> None:
        settings = Settings(
            data_dir=Path("."), database_url="sqlite://",
            executor_available=True, executor_node_types=("task", "nope"),
        )
        registry = executor_capabilities(settings)
        self.assertTrue(registry.available)
        self.assertEqual([item.value for item in registry.node_types], ["task"])
        self.assertEqual(registry.document().source, "configuration")
