"""工作流局部修改重放验收（P4）：逐操作校验、字段锁定、整体回滚与差异。"""

from __future__ import annotations

import support  # noqa: F401  先完成路径引导

import unittest
from uuid import uuid4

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
)
from flowstudio_contracts.codes import IssueCode
from flowstudio_contracts.workflow_nodes import (
    ControlEdge,
    DataBinding,
    DataTarget,
    EndConfig,
    EndNode,
    LLMConfig,
    LLMNode,
    Port,
    SpecFieldSource,
    StartConfig,
    StartNode,
    WorkflowDefinition,
    WorkflowModule,
)

from app.domain.workflow_patch import patch_preview, replay_patch
from app.domain.workflow_validation import validate_workflow


def edge(source: str, target: str, source_port: str, target_port: str) -> ControlEdge:
    return ControlEdge(source_node_id=source, target_node_id=target,
                       source_port=source_port, target_port=target_port)


def llm(node_id: str = "L1") -> LLMNode:
    return LLMNode(
        node_id=node_id, name="理解需求",
        config=LLMConfig(model_ref="deepseek", prompt_template="改写问题"),
        inputs=[Port(port="in", fields=["R1"])], outputs=[Port(port="text")],
    )


def definition() -> WorkflowDefinition:
    return WorkflowDefinition(
        workflow_id=uuid4(),
        workflow_type="software_development",
        nodes=[
            StartNode(node_id="start", name="开始", config=StartConfig(inputs=[]),
                      outputs=[Port(port="out")]),
            llm(),
            EndNode(node_id="end", name="结束", config=EndConfig(), inputs=[Port(port="in")]),
        ],
        edges=[edge("start", "L1", "out", "in"), edge("L1", "end", "text", "in")],
    )


def patch(doc: WorkflowDefinition, *operations, locked=()) -> WorkflowPatch:
    return WorkflowPatch(
        workflow_id=doc.workflow_id,
        expected_revision=1,
        operations=list(operations),
        locked_fields=list(locked),
    )


class WorkflowPatchTests(unittest.TestCase):
    def test_update_and_rename_apply_to_copy_and_stay_valid(self) -> None:
        doc = definition()
        result = replay_patch(doc, patch(
            doc,
            UpdateNodeOperation(scope="main", node_id="L1", config={"prompt_template": "新提示"}),
            RenameNodeOperation(scope="main", node_id="L1", name="新名称"),
        ), [])
        self.assertEqual(result.issues, [])
        self.assertTrue(result.validation.valid)
        self.assertEqual(result.definition.nodes[1].name, "新名称")
        self.assertEqual(result.definition.nodes[1].config.prompt_template, "新提示")
        self.assertEqual(doc.nodes[1].name, "理解需求")

    def test_failed_operation_is_reported_without_stopping_others(self) -> None:
        doc = definition()
        result = replay_patch(doc, patch(
            doc,
            ConnectOperation(scope="main", edge=edge("start", "L1", "out", "in")),
            DisconnectOperation(scope="main", edge=edge("start", "L1", "bad", "in")),
            RenameNodeOperation(scope="main", node_id="L1", name="仍被应用"),
        ), [])
        self.assertEqual(
            [item.code for item in result.issues],
            [IssueCode.DUPLICATE_EDGE, IssueCode.PATCH_OPERATION_FAILED],
        )
        self.assertEqual(result.definition.nodes[1].name, "仍被应用")
        self.assertEqual(len(result.definition.edges), 2)

    def test_locked_field_rejects_update_and_rename(self) -> None:
        doc = definition()
        locks = [PatchLockedField(scope="main", node_id="L1", field="name")]
        result = replay_patch(doc, patch(
            doc,
            RenameNodeOperation(scope="main", node_id="L1", name="不该生效"),
            UpdateNodeOperation(scope="main", node_id="L1", name="也不该生效"),
            locked=locks,
        ), [])
        self.assertEqual([item.code for item in result.issues],
                         [IssueCode.PATCH_LOCKED_FIELD, IssueCode.PATCH_LOCKED_FIELD])
        self.assertEqual(result.definition.nodes[1].name, "理解需求")

    def test_add_node_with_ports_from_patch(self) -> None:
        doc = definition()
        result = replay_patch(doc, patch(
            doc,
            AddNodeOperation(scope="main", node=llm("L2")),
            ConnectOperation(scope="main", edge=edge("start", "L2", "out", "in")),
            ConnectOperation(scope="main", edge=edge("L2", "end", "text", "in")),
        ), [])
        self.assertEqual(result.issues, [])
        self.assertEqual([node.node_id for node in result.definition.nodes],
                         ["start", "L1", "end", "L2"])
        self.assertTrue(result.validation.valid)

    def test_remove_node_requires_explicit_edges_and_bindings(self) -> None:
        doc = definition()
        incomplete = replay_patch(doc, patch(
            doc, RemoveNodeOperation(scope="main", node_id="L1"),
        ), [])
        self.assertEqual([item.code for item in incomplete.issues],
                         [IssueCode.PATCH_OPERATION_FAILED])
        self.assertEqual(len(incomplete.definition.nodes), 3)

        complete = replay_patch(doc, patch(
            doc, RemoveNodeOperation(
                scope="main", node_id="L1",
                edges=[edge("start", "L1", "out", "in"), edge("L1", "end", "text", "in")],
            ),
        ), [])
        self.assertEqual(complete.issues, [])
        self.assertEqual([node.node_id for node in complete.definition.nodes], ["start", "end"])
        self.assertEqual(complete.definition.edges, [])

    def test_bind_and_unbind_are_separate_operations(self) -> None:
        doc = definition()
        binding = DataBinding(
            binding_id="b1",
            source=SpecFieldSource(kind="spec_field", pointer="R1"),
            target=DataTarget(node_id="L1", field="R1"),
        )
        added = replay_patch(doc, patch(
            doc, BindOperation(scope="main", binding=binding),
        ), [])
        self.assertEqual(added.issues, [])
        self.assertEqual(len(added.definition.data_bindings), 1)
        removed = replay_patch(doc, patch(
            doc,
            BindOperation(scope="main", binding=binding),
            UnbindOperation(scope="main", binding_kind="data", binding_id="b1"),
        ), [])
        self.assertEqual(removed.definition.data_bindings, [])
        self.assertEqual(removed.issues, [])

    def test_preview_reports_issue_changes(self) -> None:
        doc = definition()
        before = validate_workflow(doc, [])
        preview = patch_preview(doc, patch(
            doc, DisconnectOperation(scope="main", edge=edge("L1", "end", "text", "in")),
        ), [], before)
        self.assertEqual(preview.before.node_count, preview.after.node_count)
        self.assertEqual(preview.before.edge_count, 2)
        self.assertEqual(preview.after.edge_count, 1)
        self.assertTrue(any(item.code == IssueCode.DEAD_END_PATH
                            for item in preview.issues_added))

    def test_replace_node_changes_type_and_keeps_id(self) -> None:
        doc = definition()
        # LLM 输出端口是 text；换成 agent（in/result）后需把下游连线改接 result
        result = replay_patch(doc, patch(
            doc,
            DisconnectOperation(scope="main", edge=edge("L1", "end", "text", "in")),
            ReplaceNodeOperation(scope="main", node_id="L1", node_type="agent",
                                 config={"agent_ref": "coder", "model_ref": "deepseek",
                                         "instruction": "实现任务"}),
            ConnectOperation(scope="main", edge=edge("L1", "end", "result", "in")),
        ), [])
        self.assertEqual(result.issues, [], result.issues)
        replaced = next(node for node in result.definition.nodes if node.node_id == "L1")
        self.assertEqual(replaced.type.value, "agent")
        self.assertEqual([port.port for port in replaced.inputs], ["in"])
        self.assertEqual([port.port for port in replaced.outputs], ["result"])

    def test_replace_node_respects_field_lock(self) -> None:
        doc = definition()
        locked = replay_patch(doc, patch(
            doc,
            ReplaceNodeOperation(scope="main", node_id="L1", node_type="task"),
            locked=[PatchLockedField(scope="main", node_id="L1", field="config")],
        ), [])
        self.assertEqual([item.code for item in locked.issues], [IssueCode.PATCH_LOCKED_FIELD])
        self.assertEqual(next(node for node in locked.definition.nodes
                              if node.node_id == "L1").type.value, "llm")

    def test_expand_node_creates_module_and_keeps_main_edges(self) -> None:
        doc = definition()
        module = WorkflowModule(
            module_id="mod-1", name="理解模块",
            nodes=[
                StartNode(node_id="m-start", name="模块开始", config=StartConfig(inputs=[]),
                          outputs=[Port(port="out")]),
                llm("m-L1"),
                EndNode(node_id="m-end", name="模块结束", config=EndConfig(), inputs=[Port(port="in")]),
            ],
            edges=[edge("m-start", "m-L1", "out", "in"), edge("m-L1", "m-end", "text", "in")],
        )
        result = replay_patch(doc, patch(
            doc,
            DisconnectOperation(scope="main", edge=edge("L1", "end", "text", "in")),
            ExpandNodeOperation(scope="main", node_id="L1", module=module),
            ConnectOperation(scope="main", edge=edge("L1", "end", "result", "in")),
        ), [])
        self.assertEqual(result.issues, [], result.issues)
        expanded = next(node for node in result.definition.nodes if node.node_id == "L1")
        self.assertEqual(expanded.type.value, "subflow")
        self.assertEqual(expanded.config.module_id, "mod-1")
        self.assertEqual([m.module_id for m in result.definition.modules], ["mod-1"])
        # 主画布原连线保留，数据绑定仍指向 L1
        self.assertEqual(
            [(e.source_node_id, e.target_node_id) for e in result.definition.edges],
            [("start", "L1"), ("L1", "end")],
        )
        self.assertTrue(result.validation.readiness.structure_valid)

    def test_expand_node_rejects_duplicate_module_id_and_nested_scope(self) -> None:
        doc = definition()
        module = WorkflowModule(module_id="mod-1", name="重复", nodes=[llm("m-L1")], edges=[])
        duplicate = replay_patch(doc, patch(
            doc,
            ExpandNodeOperation(scope="main", node_id="L1", module=module),
            ExpandNodeOperation(scope="main", node_id="L1", module=module),
        ), [])
        self.assertIn(IssueCode.DUPLICATE_ID, [item.code for item in duplicate.issues])

        expanded = replay_patch(doc, patch(
            doc,
            DisconnectOperation(scope="main", edge=edge("L1", "end", "text", "in")),
            ExpandNodeOperation(scope="main", node_id="L1", module=module),
        ), [])
        self.assertEqual(expanded.issues, [], expanded.issues)
        nested = replay_patch(expanded.definition, patch(
            expanded.definition,
            ExpandNodeOperation(scope="module:mod-1", node_id="m-L1", module=module),
        ), [])
        self.assertTrue(any(item.code == IssueCode.MODULE_NESTED for item in nested.issues))

    def test_locked_node_rejects_update_rename_and_delete(self) -> None:
        doc = definition()
        doc.nodes[1].locked = True
        for operation in (
            UpdateNodeOperation(scope="main", node_id="L1", config={"prompt_template": "改"}),
            RenameNodeOperation(scope="main", node_id="L1", name="改名"),
            RemoveNodeOperation(scope="main", node_id="L1", edges=[], bindings=[]),
        ):
            result = replay_patch(doc, patch(doc, operation), [])
            self.assertEqual([item.code for item in result.issues], [IssueCode.PATCH_LOCKED_FIELD],
                             operation)
            self.assertEqual(next(node for node in result.definition.nodes
                                  if node.node_id == "L1").name, "理解需求")

    def test_locked_node_rejects_edge_and_binding_changes(self) -> None:
        doc = definition()
        doc.nodes[1].locked = True
        connect = replay_patch(doc, patch(
            doc, ConnectOperation(scope="main", edge=edge("L1", "end", "text", "in")),
        ), [])
        self.assertEqual([item.code for item in connect.issues], [IssueCode.PATCH_LOCKED_FIELD])

        disconnect = replay_patch(doc, patch(
            doc, DisconnectOperation(scope="main", edge=edge("start", "L1", "out", "in")),
        ), [])
        self.assertEqual([item.code for item in disconnect.issues], [IssueCode.PATCH_LOCKED_FIELD])

    def test_unlocked_node_still_accepts_edits(self) -> None:
        doc = definition()
        result = replay_patch(doc, patch(
            doc, RenameNodeOperation(scope="main", node_id="L1", name="新名称"),
        ), [])
        self.assertEqual(result.issues, [])
        self.assertEqual(next(node for node in result.definition.nodes
                              if node.node_id == "L1").name, "新名称")
