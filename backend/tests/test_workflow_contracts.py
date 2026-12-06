"""工作流契约验收：节点注册表、类型化节点与工作流定义的形状约束（P1）。"""

from __future__ import annotations

import support  # noqa: F401  先完成路径引导

import unittest
from uuid import uuid4

import pytest
from pydantic import ValidationError

from flowstudio_contracts.node_registry import (
    NODE_SPECS,
    CapabilityRef,
    CapabilityRegistry,
    node_spec,
    registry_document,
)
from flowstudio_contracts.workflow_nodes import (
    ExecutionSupport,
    NodeType,
    StartNode,
    SubflowConfig,
    SubflowNode,
    WorkflowDefinition,
    WorkflowModule,
)


def minimal_definition(**overrides) -> WorkflowDefinition:
    payload = {
        "workflow_id": str(uuid4()),
        "workflow_type": "software_development",
        "nodes": [
            StartNode(node_id="start", name="开始", config={"inputs": []}, outputs=[{"port": "out"}]),
        ],
        "edges": [],
    }
    payload.update(overrides)
    return WorkflowDefinition.model_validate(payload)


class NodeRegistryTest(unittest.TestCase):
    def test_registry_covers_the_core_node_types(self) -> None:
        self.assertEqual(
            [spec.type.value for spec in NODE_SPECS.values()],
            ["start", "task", "llm", "agent", "multi_agent", "tool", "knowledge_retrieval",
             "code", "http", "condition", "human", "merge", "loop", "subflow", "end"],
        )

    def test_every_spec_declares_ports_config_and_execution_support(self) -> None:
        for spec in NODE_SPECS.values():
            self.assertTrue(spec.display_name)
            self.assertTrue(spec.icon_key)
            self.assertIn("required", spec.config_schema)
            self.assertIsInstance(spec.execution_support, ExecutionSupport)
            if spec.type is not NodeType.START:
                self.assertTrue(spec.input_ports, spec.type)
            if spec.type is not NodeType.END:
                self.assertTrue(spec.output_ports, spec.type)

    def test_declared_nodes_have_required_config_while_control_nodes_do_not(self) -> None:
        self.assertEqual(NODE_SPECS[NodeType.TASK].config_schema["required"],
                         ["description", "assigned_role", "priority", "deliverables", "acceptance_criteria"])
        self.assertEqual(NODE_SPECS[NodeType.START].config_schema["required"], [])
        self.assertEqual(NODE_SPECS[NodeType.END].config_schema["required"], [])

    def test_condition_and_human_expose_two_branches(self) -> None:
        self.assertEqual(NODE_SPECS[NodeType.CONDITION].output_ports, ["true", "false"])
        self.assertEqual(NODE_SPECS[NodeType.HUMAN].output_ports, ["approved", "rejected"])

    def test_subflow_spec_is_builtin_and_needs_a_module(self) -> None:
        spec = NODE_SPECS[NodeType.SUBFLOW]
        self.assertEqual(spec.input_ports, ["in"])
        self.assertEqual(spec.output_ports, ["result"])
        self.assertEqual(spec.config_schema["required"], ["module_id", "name"])
        self.assertIs(spec.execution_support, ExecutionSupport.BUILTIN)
        self.assertEqual(spec.category, "control")

    def test_unknown_node_type_returns_none(self) -> None:
        self.assertIsNone(node_spec("quantum"))
        self.assertIsNotNone(node_spec("task"))

    def test_registry_document_lists_nodes_without_credentials(self) -> None:
        registry = CapabilityRegistry([CapabilityRef(ref="deepseek", kind="model", label="DeepSeek")])
        document = registry_document(registry)
        self.assertEqual(len(document.nodes), 15)
        self.assertEqual([item.ref for item in document.resources], ["deepseek"])

    def test_capability_rejects_credential_fields(self) -> None:
        with pytest.raises(ValidationError):
            CapabilityRef(ref="m1", kind="model", label="模型", metadata={"api_key": "secret"})
        with pytest.raises(ValidationError):
            CapabilityRef(ref="m1", kind="unknown", label="模型")


class WorkflowDefinitionTest(unittest.TestCase):
    def test_unknown_node_type_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            minimal_definition(nodes=[{"node_id": "x", "type": "quantum", "name": "n", "config": {}}])

    def test_duplicate_node_ids_are_rejected(self) -> None:
        with pytest.raises(ValidationError):
            minimal_definition(nodes=[
                {"node_id": "dup", "type": "start", "name": "开始", "config": {}},
                {"node_id": "dup", "type": "end", "name": "结束", "config": {}},
            ])

    def test_duplicate_binding_ids_are_rejected(self) -> None:
        with pytest.raises(ValidationError):
            minimal_definition(
                nodes=[
                    {"node_id": "start", "type": "start", "name": "开始", "config": {}},
                    {"node_id": "T01", "type": "task", "name": "任务", "config": {
                        "description": "d", "assigned_role": "engineer", "priority": "high",
                        "deliverables": [{"id": "doc", "text": "产出"}], "acceptance_criteria": ["可验收"]}},
                ],
                data_bindings=[
                    {"binding_id": "b1", "source": {"kind": "spec_field", "pointer": "/requirements"},
                     "target": {"node_id": "T01", "field": "requirements"}},
                ],
                resource_bindings=[
                    {"binding_id": "b1", "node_id": "T01", "kind": "model", "ref": "m1"},
                ],
            )

    def test_task_node_requires_acceptance_criteria(self) -> None:
        with pytest.raises(ValidationError):
            minimal_definition(nodes=[{
                "node_id": "T01", "type": "task", "name": "任务",
                "config": {"description": "d", "assigned_role": "engineer", "priority": "high",
                           "deliverables": [{"id": "doc", "text": "产出"}], "acceptance_criteria": []},
            }])

    def test_readiness_cannot_skip_structure(self) -> None:
        from flowstudio_contracts.workflow_nodes import WorkflowReadiness

        with pytest.raises(ValidationError):
            WorkflowReadiness(structure_valid=False, config_complete=True, execution_ready=False)


def module_payload(**overrides) -> dict:
    payload = {
        "module_id": "mod-build",
        "name": "build",
        "summary": "阶段 build，2 个任务",
        "nodes": [
            {"node_id": "start", "type": "start", "name": "开始", "config": {"inputs": []}},
            {"node_id": "T01", "type": "task", "name": "任务", "config": {
                "description": "d", "assigned_role": "developer", "priority": "high",
                "deliverables": [{"id": "doc", "text": "产出"}], "acceptance_criteria": ["可验收"]}},
            {"node_id": "end", "type": "end", "name": "结束", "config": {}},
        ],
        "edges": [
            {"source_node_id": "start", "target_node_id": "T01", "source_port": "out", "target_port": "in"},
            {"source_node_id": "T01", "target_node_id": "end", "source_port": "result", "target_port": "in"},
        ],
        "task_refs": ["T01"],
    }
    payload.update(overrides)
    return payload


def subflow_node(module_id: str = "mod-build", node_id: str | None = None) -> SubflowNode:
    return SubflowNode(
        node_id=node_id or module_id,
        name="build",
        config=SubflowConfig(module_id=module_id, name="build", summary="阶段 build", task_count=1),
        inputs=[{"port": "in"}],
        outputs=[{"port": "result", "fields": ["doc"]}],
    )


class WorkflowModuleTest(unittest.TestCase):
    def test_module_rejects_duplicate_node_ids(self) -> None:
        with pytest.raises(ValidationError):
            WorkflowModule.model_validate(module_payload(nodes=[
                {"node_id": "dup", "type": "start", "name": "开始", "config": {}},
                {"node_id": "dup", "type": "end", "name": "结束", "config": {}},
            ]))

    def test_subflow_must_reference_an_existing_module(self) -> None:
        with pytest.raises(ValidationError):
            minimal_definition(
                nodes=[StartNode(node_id="start", name="开始", config={}), subflow_node("mod-missing")],
                modules=[module_payload()],
            )

    def test_duplicate_module_ids_are_rejected(self) -> None:
        with pytest.raises(ValidationError):
            minimal_definition(
                nodes=[StartNode(node_id="start", name="开始", config={}), subflow_node()],
                modules=[module_payload(), module_payload()],
            )

    def test_subflow_node_keeps_module_binding_and_task_refs(self) -> None:
        definition = minimal_definition(
            nodes=[StartNode(node_id="start", name="开始", config={}), subflow_node()],
            modules=[module_payload()],
        )

        node = next(item for item in definition.nodes if item.type is NodeType.SUBFLOW)
        self.assertEqual(node.config.module_id, "mod-build")
        self.assertEqual(node.config.task_count, 1)
        self.assertEqual(definition.modules[0].task_refs, ["T01"])
