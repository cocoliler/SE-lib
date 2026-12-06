"""工作流确定性校验验收：结构、配置、执行三态与三类关系（P1 案例 A/B/C）。"""

from __future__ import annotations

import support  # noqa: F401  先完成路径引导

import unittest
from uuid import uuid4

from pydantic import ValidationError

from flowstudio_contracts.node_registry import NODE_SPECS, CapabilityRef, CapabilityRegistry
from flowstudio_contracts.tasks import TaskProposal
from flowstudio_contracts.workflow_nodes import (
    AgentConfig,
    AgentNode,
    CodeConfig,
    CodeNode,
    ConditionConfig,
    ConditionNode,
    ControlEdge,
    DataBinding,
    DataTarget,
    EndConfig,
    EndNode,
    ExecutionPolicy,
    ExecutionSupport,
    HttpConfig,
    HttpNode,
    HumanConfig,
    HumanNode,
    KnowledgeRetrievalConfig,
    KnowledgeRetrievalNode,
    LLMConfig,
    LLMNode,
    LoopConfig,
    LoopNode,
    MergeConfig,
    MergeNode,
    MultiAgentConfig,
    MultiAgentNode,
    NodeOutputSource,
    NodeType,
    Port,
    ResourceBinding,
    SpecFieldSource,
    StartConfig,
    StartNode,
    SubflowConfig,
    SubflowNode,
    WorkflowDefinition,
    WorkflowInput,
    WorkflowModule,
)
from support import task

from app.domain.workflow_compiler import compile_workflow
from app.domain.workflow_validation import validate_workflow


def edge(source: str, target: str, source_port: str = "result", target_port: str = "in") -> ControlEdge:
    return ControlEdge(source_node_id=source, target_node_id=target,
                       source_port=source_port, target_port=target_port)


def proposal(*tasks) -> TaskProposal:
    return TaskProposal(schema_version="1.0", tasks=list(tasks), blocking_questions=[])


def definition(nodes, edges, *, bindings=(), resources=(), modules=(), inputs=()) -> WorkflowDefinition:
    return WorkflowDefinition(
        workflow_id=uuid4(),
        workflow_type="software_development",
        nodes=nodes,
        edges=list(edges),
        data_bindings=list(bindings),
        resource_bindings=list(resources),
        modules=list(modules),
        inputs=list(inputs),
    )


def codes(report) -> set[str]:
    return {item.code.value for item in report.errors}


def agent_workflow(*, with_capabilities: bool = True, with_bindings: bool = True) -> tuple[WorkflowDefinition, CapabilityRegistry]:
    nodes = [
        StartNode(node_id="start", name="开始", config=StartConfig(inputs=[]), outputs=[Port(port="out")]),
        LLMNode(node_id="L1", name="理解需求", config=LLMConfig(model_ref="deepseek", prompt_template="改写问题"),
                inputs=[Port(port="in")], outputs=[Port(port="text")]),
        AgentNode(node_id="A1", name="修复缺陷",
                  config=AgentConfig(agent_ref="coder", instruction="根据检索结果修改代码", tool_refs=["fs"]),
                  inputs=[Port(port="in")], outputs=[Port(port="result")]),
        HumanNode(node_id="H1", name="人工验收", config=HumanConfig(prompt="确认修复结果"),
                  inputs=[Port(port="in")], outputs=[Port(port="approved"), Port(port="rejected")]),
        EndNode(node_id="end", name="结束", config=EndConfig(), inputs=[Port(port="in")]),
    ]
    edges = [
        edge("start", "L1", "out", "in"),
        edge("L1", "A1", "text", "in"),
        edge("A1", "H1", "result", "in"),
        edge("H1", "end", "approved", "in"),
        edge("H1", "end", "rejected", "in"),
    ]
    resources = [
        ResourceBinding(binding_id="r1", node_id="L1", kind="model", ref="deepseek"),
        ResourceBinding(binding_id="r2", node_id="A1", kind="agent", ref="coder"),
        ResourceBinding(binding_id="r3", node_id="A1", kind="tool", ref="fs"),
    ] if with_bindings else []
    capabilities = CapabilityRegistry([
        CapabilityRef(ref="deepseek", kind="model", label="DeepSeek"),
        CapabilityRef(ref="coder", kind="agent", label="Coding Agent"),
        CapabilityRef(ref="fs", kind="tool", label="文件工具"),
    ]) if with_capabilities else None
    return definition(nodes, edges, resources=resources), capabilities


START_PAYLOAD = {"node_id": "start", "type": "start", "name": "开始", "config": {"inputs": []}}
END_PAYLOAD = {"node_id": "end", "type": "end", "name": "结束", "config": {}}
TASK_PAYLOAD = {"description": "d", "assigned_role": "developer", "priority": "high",
                "deliverables": [{"id": "doc", "text": "产出"}], "acceptance_criteria": ["可验收"]}


def task_payload(node_id: str) -> dict:
    return {"node_id": node_id, "type": "task", "name": f"任务 {node_id}", "config": dict(TASK_PAYLOAD)}


def subflow_payload(module_id: str) -> dict:
    return {"node_id": module_id, "type": "subflow", "name": module_id,
            "config": {"module_id": module_id, "name": module_id}}


def edge_payload(source: str, target: str, source_port: str = "result", target_port: str = "in") -> dict:
    return {"source_node_id": source, "target_node_id": target,
            "source_port": source_port, "target_port": target_port}


def module(module_id: str, *, nodes=None, edges=None, bindings=()) -> WorkflowModule:
    return WorkflowModule.model_validate({
        "module_id": module_id,
        "name": module_id,
        "nodes": nodes if nodes is not None else [START_PAYLOAD, END_PAYLOAD],
        "edges": edges if edges is not None else [edge_payload("start", "end", "out", "in")],
        "data_bindings": list(bindings),
    })


def subflow_node(module_id: str, *, fields: tuple[str, ...] = (), node_id: str | None = None) -> SubflowNode:
    return SubflowNode(
        node_id=node_id or module_id,
        name=module_id,
        config=SubflowConfig(module_id=module_id, name=module_id, summary=f"模块 {module_id}",
                             task_count=0),
        inputs=[Port(port="in")],
        outputs=[Port(port="result", fields=list(fields))],
    )


def modular_workflow() -> WorkflowDefinition:
    tasks = [task(f"T{index:02d}", stage="design" if index <= 4 else "build") for index in range(1, 10)]
    return compile_workflow(TaskProposal(schema_version="1.0", tasks=tasks, blocking_questions=[]))


class CaseASoftwareProjectTest(unittest.TestCase):
    """案例 A：普通软件开发项目的任务计划。"""

    def setUp(self) -> None:
        tasks = [
            task("T01", stage="design", category="design", role="architect", requirements=("R-01",)),
            task("T02", dependencies=("T01",), requirements=("R-02",)),
            task("T03", dependencies=("T01",), requirements=("R-03",)),
            task("T04", dependencies=("T02", "T03"), requirements=("R-04",)),
        ]
        proposal = TaskProposal(schema_version="1.0", tasks=tasks, blocking_questions=[])
        self.workflow = compile_workflow(proposal)
        self.report = validate_workflow(self.workflow, ["R-01", "R-02", "R-03", "R-04"])

    def test_plan_is_valid_and_fully_covered(self) -> None:
        self.assertTrue(self.report.valid, [item.code.value for item in self.report.errors])
        self.assertEqual(self.report.coverage.uncovered_ids, [])

    def test_structure_and_config_ready_but_executor_missing(self) -> None:
        self.assertTrue(self.report.readiness.structure_valid)
        self.assertTrue(self.report.readiness.config_complete)
        self.assertFalse(self.report.readiness.execution_ready)
        self.assertEqual([item.code.value for item in self.report.warnings], ["EXECUTOR_NOT_WIRED"])

    def test_report_binds_rules_version_and_input_hash(self) -> None:
        self.assertEqual(self.report.rules_version, "1.0")
        self.assertRegex(self.report.input_hash, r"^[0-9a-f]{64}$")

    def test_task_node_can_mount_tool_to_become_wired(self) -> None:
        """task 节点允许挂 tool 能力（执行委托给工具），挂载后不再产生接线警告。"""
        workflow = self.workflow.model_copy(update={"resource_bindings": [
            ResourceBinding(binding_id="r-t01", node_id="T01", kind="tool", ref="fs"),
            ResourceBinding(binding_id="r-t02", node_id="T02", kind="tool", ref="fs"),
            ResourceBinding(binding_id="r-t03", node_id="T03", kind="tool", ref="fs"),
            ResourceBinding(binding_id="r-t04", node_id="T04", kind="tool", ref="fs"),
        ]})
        capabilities = CapabilityRegistry([CapabilityRef(ref="fs", kind="tool", label="文件工具")])
        report = validate_workflow(workflow, ["R-01", "R-02", "R-03", "R-04"],
                                   capabilities=capabilities, executor_available=True)

        self.assertTrue(report.valid, [item.code.value for item in report.errors])
        self.assertEqual(report.warnings, [])
        self.assertTrue(report.readiness.execution_ready)


class CaseBAgentProjectTest(unittest.TestCase):
    """案例 B：Agent 应用项目，含 LLM/Agent/工具挂载/人工审核。"""

    def test_declared_nodes_and_capabilities_validate(self) -> None:
        workflow, capabilities = agent_workflow()
        report = validate_workflow(workflow, capabilities=capabilities)

        self.assertTrue(report.valid, [item.code.value for item in report.errors])
        self.assertTrue(report.readiness.structure_valid)
        self.assertTrue(report.readiness.config_complete)
        self.assertFalse(report.readiness.execution_ready)
        self.assertEqual(report.warnings, [])

    def test_wired_workflow_becomes_runnable_only_with_executor(self) -> None:
        workflow, capabilities = agent_workflow()
        report = validate_workflow(workflow, capabilities=capabilities, executor_available=True)

        self.assertTrue(report.readiness.execution_ready)

    def test_unregistered_capability_is_rejected(self) -> None:
        workflow, _ = agent_workflow(with_capabilities=False)
        # 某一类已配置时，引用必须命中；空注册表视为"该类未登记"不做存在性校验。
        configured = CapabilityRegistry([
            CapabilityRef(ref="other-model", kind="model", label="Other"),
            CapabilityRef(ref="other-agent", kind="agent", label="Other"),
            CapabilityRef(ref="other-tool", kind="tool", label="Other"),
        ])
        report = validate_workflow(workflow, capabilities=configured)

        self.assertIn("INVALID_RESOURCE_BINDING", codes(report))
        self.assertFalse(report.readiness.structure_valid)

    def test_resource_binding_must_match_node_type(self) -> None:
        workflow, capabilities = agent_workflow()
        broken = workflow.model_copy(update={"resource_bindings": [
            ResourceBinding(binding_id="r9", node_id="H1", kind="model", ref="deepseek"),
        ]})
        report = validate_workflow(broken, capabilities=capabilities)

        self.assertIn("INVALID_RESOURCE_BINDING", codes(report))

    def test_unwired_declared_nodes_keep_the_workflow_as_draft(self) -> None:
        workflow, capabilities = agent_workflow(with_bindings=False)
        report = validate_workflow(workflow, capabilities=capabilities)

        self.assertTrue(report.valid)
        self.assertFalse(report.readiness.execution_ready)
        self.assertEqual([item.code.value for item in report.warnings], ["EXECUTOR_NOT_WIRED"])

    def test_builtin_only_workflow_is_execution_ready(self) -> None:
        workflow = definition(
            [StartNode(node_id="start", name="开始", config=StartConfig(), outputs=[Port(port="out")]),
             EndNode(node_id="end", name="结束", config=EndConfig(), inputs=[Port(port="in")])],
            [edge("start", "end", "out", "in")],
        )
        report = validate_workflow(workflow)

        self.assertTrue(report.readiness.execution_ready)


class CaseCInvalidWorkflowTest(unittest.TestCase):
    """案例 C：非法工作流，校验器必须定位到节点与字段。"""

    def base(self) -> WorkflowDefinition:
        tasks = [
            task("A", requirements=("R-01",)),
            task("B", dependencies=("A",), requirements=("R-02",)),
        ]
        return compile_workflow(TaskProposal(schema_version="1.0", tasks=tasks, blocking_questions=[]))

    def test_cycle_is_located_with_edges(self) -> None:
        workflow = self.base()
        broken = workflow.model_copy(update={"edges": [*workflow.edges, edge("B", "A")]})
        report = validate_workflow(broken, ["R-01", "R-02"])

        self.assertIn("CYCLE", codes(report))
        cycle = next(item for item in report.errors if item.code.value == "CYCLE")
        self.assertEqual(cycle.task_ids, ["A", "B", "A"])
        self.assertTrue(cycle.edges)
        self.assertFalse(report.readiness.structure_valid)

    def test_unknown_port_self_edge_and_duplicate_edge(self) -> None:
        workflow = self.base()
        broken = workflow.model_copy(update={"edges": [
            *workflow.edges,
            edge("A", "B", "nope", "in"),
            edge("B", "B"),
            edge("A", "B"),
        ]})
        report = validate_workflow(broken, ["R-01", "R-02"])

        self.assertIn("EDGE_PORT_UNKNOWN", codes(report))
        self.assertIn("SELF_EDGE", codes(report))
        self.assertIn("DUPLICATE_EDGE", codes(report))

    def test_missing_endpoint_and_unreachable_node(self) -> None:
        workflow = self.base()
        broken = workflow.model_copy(update={"edges": [
            item for item in workflow.edges if item.source_node_id != "start"
        ] + [edge("ghost", "A")]})
        report = validate_workflow(broken, ["R-01", "R-02"])

        self.assertIn("EDGE_ENDPOINT_MISSING", codes(report))
        self.assertIn("UNREACHABLE_NODE", codes(report))

    def test_invalid_data_binding_points_at_field(self) -> None:
        workflow = self.base()
        broken = workflow.model_copy(update={"data_bindings": [
            DataBinding(binding_id="b1", source=NodeOutputSource(node_id="A", field="missing"),
                        target=DataTarget(node_id="B", field="input")),
        ]})
        report = validate_workflow(broken, ["R-01", "R-02"])

        self.assertIn("INVALID_BINDING", codes(report))
        self.assertFalse(report.readiness.config_complete)

    def test_binding_must_come_from_upstream(self) -> None:
        workflow = self.base()
        broken = workflow.model_copy(update={"data_bindings": [
            DataBinding(binding_id="b1", source=NodeOutputSource(node_id="B", field="D-B"),
                        target=DataTarget(node_id="A", field="input")),
        ]})
        report = validate_workflow(broken, ["R-01", "R-02"])

        messages = " ".join(item.message for item in report.errors)
        self.assertIn("INVALID_BINDING", codes(report))
        self.assertIn("不在", messages)
        self.assertIn("上游", messages)
        self.assertFalse(report.readiness.config_complete)

    def test_dependency_binding_is_upstream(self) -> None:
        report = validate_workflow(self.base(), ["R-01", "R-02"])

        self.assertNotIn("INVALID_BINDING", codes(report))
        self.assertTrue(report.readiness.config_complete)

    def test_uncovered_requirement_blocks_configuration(self) -> None:
        report = validate_workflow(self.base(), ["R-01", "R-99"])

        self.assertIn("REQUIRED_UNCOVERED", codes(report))
        self.assertEqual(report.coverage.uncovered_ids, ["R-99"])
        self.assertTrue(report.readiness.structure_valid)
        self.assertFalse(report.readiness.config_complete)

    def test_incomplete_condition_branches_and_single_input_merge(self) -> None:
        nodes = [
            StartNode(node_id="start", name="开始", config=StartConfig(), outputs=[Port(port="out")]),
            ConditionNode(node_id="C1", name="条件", config=ConditionConfig(expression="ok == true"),
                          inputs=[Port(port="in")], outputs=[Port(port="true"), Port(port="false")]),
            MergeNode(node_id="M1", name="汇合", config=MergeConfig(strategy="all"),
                      inputs=[Port(port="in")], outputs=[Port(port="merged")]),
            EndNode(node_id="end", name="结束", config=EndConfig(), inputs=[Port(port="in")]),
        ]
        edges = [
            edge("start", "C1", "out", "in"),
            edge("C1", "M1", "true", "in"),
            edge("M1", "end", "merged", "in"),
        ]
        report = validate_workflow(definition(nodes, edges), [])

        self.assertIn("INVALID_NODE_CONFIG", codes(report))
        messages = " ".join(item.message for item in report.errors)
        self.assertIn("false", messages)
        self.assertIn("上游少于两个", messages)

    def test_invalid_condition_expression_is_rejected(self) -> None:
        nodes = [
            StartNode(node_id="start", name="开始", config=StartConfig(), outputs=[Port(port="out")]),
            ConditionNode(node_id="C1", name="条件", config=ConditionConfig(expression="ok && true"),
                          inputs=[Port(port="in")], outputs=[Port(port="true"), Port(port="false")]),
            MergeNode(node_id="M1", name="汇合", config=MergeConfig(strategy="all"),
                      inputs=[Port(port="in")], outputs=[Port(port="merged")]),
            EndNode(node_id="end", name="结束", config=EndConfig(), inputs=[Port(port="in")]),
        ]
        edges = [
            edge("start", "C1", "out", "in"),
            edge("C1", "M1", "true", "in"),
            edge("C1", "M1", "false", "in"),
            edge("M1", "end", "merged", "in"),
        ]
        report = validate_workflow(definition(nodes, edges), [])

        self.assertIn("INVALID_NODE_CONFIG", codes(report))
        issue = next(item for item in report.errors if "表达式" in item.message)
        self.assertEqual(issue.path, "/nodes/1/config/expression")

    def test_dead_end_path_is_reported(self) -> None:
        workflow = self.base()
        broken = workflow.model_copy(update={"edges": [
            item for item in workflow.edges if item.target_node_id != "end"
        ] + [edge("start", "end", "out", "in")]})
        report = validate_workflow(broken, ["R-01", "R-02"])

        self.assertIn("DEAD_END_PATH", codes(report))


class ModuleValidationTest(unittest.TestCase):
    """模块化主工作流：子工作流可见、可达，且只允许一层折叠。"""

    def test_nested_module_is_rejected(self) -> None:
        inner = module("mod-b")
        nested = module(
            "mod-a",
            nodes=[START_PAYLOAD, subflow_payload("mod-b"), END_PAYLOAD],
            edges=[edge_payload("start", "mod-b", "out", "in"),
                   edge_payload("mod-b", "end", "result", "in")],
        )
        workflow = definition(
            [StartNode(node_id="start", name="开始", config=StartConfig(), outputs=[Port(port="out")]),
             subflow_node("mod-a", fields=("doc",)),
             EndNode(node_id="end", name="结束", config=EndConfig(), inputs=[Port(port="in")])],
            [edge("start", "mod-a", "out", "in"), edge("mod-a", "end")],
            modules=[nested, inner],
        )
        report = validate_workflow(workflow)

        self.assertIn("MODULE_NESTED", codes(report))
        nested_issue = next(item for item in report.errors if item.code.value == "MODULE_NESTED")
        self.assertEqual(nested_issue.path, "/modules/0/nodes")
        self.assertEqual(nested_issue.task_ids, ["mod-b"])

    def test_dangling_module_reference_is_reported(self) -> None:
        broken = modular_workflow().model_copy(update={"modules": []})
        report = validate_workflow(broken)

        self.assertIn("MODULE_REF_MISSING", codes(report))

    def test_unreferenced_module_only_warns(self) -> None:
        workflow = definition(
            [StartNode(node_id="start", name="开始", config=StartConfig(), outputs=[Port(port="out")]),
             EndNode(node_id="end", name="结束", config=EndConfig(), inputs=[Port(port="in")])],
            [edge("start", "end", "out", "in")],
            modules=[module("mod-x")],
        )
        report = validate_workflow(workflow)

        self.assertTrue(report.valid)
        self.assertIn("UNREFERENCED_MODULE", {item.code.value for item in report.warnings})
        self.assertTrue(report.readiness.execution_ready)

    def test_module_only_builtin_workflow_is_execution_ready(self) -> None:
        workflow = definition(
            [StartNode(node_id="start", name="开始", config=StartConfig(), outputs=[Port(port="out")]),
             subflow_node("mod-a"),
             EndNode(node_id="end", name="结束", config=EndConfig(), inputs=[Port(port="in")])],
            [edge("start", "mod-a", "out", "in"), edge("mod-a", "end")],
            modules=[module("mod-a")],
        )
        report = validate_workflow(workflow)

        self.assertTrue(report.valid, [item.code.value for item in report.errors])
        self.assertTrue(report.readiness.execution_ready)

    def test_cycle_inside_module_is_located_under_module_path(self) -> None:
        workflow = definition(
            [StartNode(node_id="start", name="开始", config=StartConfig(), outputs=[Port(port="out")]),
             subflow_node("mod-a"),
             EndNode(node_id="end", name="结束", config=EndConfig(), inputs=[Port(port="in")])],
            [edge("start", "mod-a", "out", "in"), edge("mod-a", "end")],
            modules=[module(
                "mod-a",
                nodes=[START_PAYLOAD, task_payload("A"), task_payload("B"), END_PAYLOAD],
                edges=[edge_payload("start", "A", "out", "in"),
                       edge_payload("A", "B"),
                       edge_payload("B", "A"),
                       edge_payload("B", "end")],
            )],
        )
        report = validate_workflow(workflow)

        self.assertIn("CYCLE", codes(report))
        cycle = next(item for item in report.errors if item.code.value == "CYCLE")
        self.assertTrue(cycle.path.startswith("/modules/0/"), cycle.path)
        self.assertFalse(report.readiness.structure_valid)

    def test_module_binding_to_missing_node_is_located(self) -> None:
        workflow = definition(
            [StartNode(node_id="start", name="开始", config=StartConfig(), outputs=[Port(port="out")]),
             subflow_node("mod-a"),
             EndNode(node_id="end", name="结束", config=EndConfig(), inputs=[Port(port="in")])],
            [edge("start", "mod-a", "out", "in"), edge("mod-a", "end")],
            modules=[module(
                "mod-a",
                nodes=[START_PAYLOAD, task_payload("A"), END_PAYLOAD],
                edges=[edge_payload("start", "A", "out", "in"), edge_payload("A", "end")],
                bindings=[{"binding_id": "b1",
                           "source": {"kind": "spec_field", "pointer": "/requirements"},
                           "target": {"node_id": "ghost", "field": "requirements"}}],
            )],
        )
        report = validate_workflow(workflow)

        self.assertIn("INVALID_BINDING", codes(report))
        issue = next(item for item in report.errors if item.code.value == "INVALID_BINDING")
        self.assertEqual(issue.path, "/modules/0/data_bindings/0")


class ValidatorReinforcementTest(unittest.TestCase):
    """校验器补强：分支与汇合配对、输入输出相容、执行策略合法。"""

    def branch_workflow(self, *, false_target: str = "M1") -> WorkflowDefinition:
        nodes = [
            StartNode(node_id="start", name="开始", config=StartConfig(), outputs=[Port(port="out")]),
            ConditionNode(node_id="C1", name="条件", config=ConditionConfig(expression="ok == true"),
                          inputs=[Port(port="in")], outputs=[Port(port="true"), Port(port="false")]),
            MergeNode(node_id="M1", name="汇合", config=MergeConfig(strategy="all"),
                      inputs=[Port(port="in")], outputs=[Port(port="merged")]),
            EndNode(node_id="end", name="结束", config=EndConfig(), inputs=[Port(port="in")]),
        ]
        edges = [
            edge("start", "C1", "out", "in"),
            edge("C1", "M1", "true", "in"),
            edge("C1", false_target, "false", "in"),
            edge("M1", "end", "merged", "in"),
        ]
        return definition(nodes, edges)

    def test_branches_must_merge_into_the_same_merge_node(self) -> None:
        report = validate_workflow(self.branch_workflow(false_target="end"), [])

        self.assertIn("BRANCH_MERGE_MISMATCH", codes(report))
        issue = next(item for item in report.errors if item.code.value == "BRANCH_MERGE_MISMATCH")
        self.assertEqual(issue.task_ids, ["C1"])
        self.assertFalse(report.readiness.structure_valid)

    def test_branches_merging_into_different_merge_nodes_are_rejected(self) -> None:
        nodes = [
            StartNode(node_id="start", name="开始", config=StartConfig(), outputs=[Port(port="out")]),
            ConditionNode(node_id="C1", name="条件", config=ConditionConfig(expression="ok == true"),
                          inputs=[Port(port="in")], outputs=[Port(port="true"), Port(port="false")]),
            MergeNode(node_id="M1", name="汇合一", config=MergeConfig(strategy="all"),
                      inputs=[Port(port="in")], outputs=[Port(port="merged")]),
            MergeNode(node_id="M2", name="汇合二", config=MergeConfig(strategy="any"),
                      inputs=[Port(port="in")], outputs=[Port(port="merged")]),
            EndNode(node_id="end", name="结束", config=EndConfig(), inputs=[Port(port="in")]),
        ]
        edges = [
            edge("start", "C1", "out", "in"),
            edge("C1", "M1", "true", "in"),
            edge("C1", "M2", "false", "in"),
            edge("M1", "end", "merged", "in"),
            edge("M2", "end", "merged", "in"),
        ]
        report = validate_workflow(definition(nodes, edges), [])

        self.assertIn("BRANCH_MERGE_MISMATCH", codes(report))
        message = " ".join(item.message for item in report.errors)
        self.assertIn("M1", message)
        self.assertIn("M2", message)

    def test_binding_to_node_without_input_port_is_rejected(self) -> None:
        workflow = compile_workflow(proposal(task("T1")))
        broken = workflow.model_copy(update={"data_bindings": [
            DataBinding(binding_id="b1", source=SpecFieldSource(pointer="/requirements"),
                        target=DataTarget(node_id="start", field="input")),
        ]})

        report = validate_workflow(broken, [])

        self.assertIn("INVALID_BINDING", codes(report))
        self.assertTrue(any("没有输入端口" in issue.message for issue in report.errors))

    def test_declared_input_fields_must_be_covered_by_bindings(self) -> None:
        workflow = compile_workflow(proposal(task("T1")))
        target = next(node for node in workflow.nodes if node.node_id == "T1")
        target.inputs = [Port(port="in", fields=["R1", "R2"])]
        broken = workflow.model_copy(update={"data_bindings": [
            DataBinding(binding_id="b1", source=SpecFieldSource(pointer="/requirements"),
                        target=DataTarget(node_id="T1", field="R1")),
        ]})

        report = validate_workflow(broken, [])

        self.assertIn("MISSING_INPUT", codes(report))
        issue = next(item for item in report.errors if item.code.value == "MISSING_INPUT")
        self.assertIn("R2", issue.message)
        self.assertFalse(report.readiness.config_complete)

    def test_field_types_must_be_compatible_when_both_declared(self) -> None:
        workflow = compile_workflow(proposal(task("T1"), task("T2", dependencies=("T1",))))
        source = next(node for node in workflow.nodes if node.node_id == "T1")
        source.outputs = [Port(port="result", fields=["doc"], field_types={"doc": "text"})]
        target = next(node for node in workflow.nodes if node.node_id == "T2")
        target.inputs = [Port(port="in", fields=["doc"], field_types={"doc": "document"})]
        broken = workflow.model_copy(update={"data_bindings": [
            DataBinding(binding_id="b1", source=NodeOutputSource(node_id="T1", field="doc"),
                        target=DataTarget(node_id="T2", field="doc")),
        ]})

        report = validate_workflow(broken, [])

        self.assertIn("TYPE_MISMATCH", codes(report))
        issue = next(item for item in report.errors if item.code.value == "TYPE_MISMATCH")
        self.assertIn("text", issue.message)
        self.assertIn("document", issue.message)

    def test_compatible_field_types_pass_and_unknown_type_is_rejected(self) -> None:
        workflow = compile_workflow(proposal(task("T1"), task("T2", dependencies=("T1",))))
        source = next(node for node in workflow.nodes if node.node_id == "T1")
        source.outputs = [Port(port="result", fields=["doc"], field_types={"doc": "document"})]
        target = next(node for node in workflow.nodes if node.node_id == "T2")
        target.inputs = [Port(port="in", fields=["doc"], field_types={"doc": "document"})]
        ok = workflow.model_copy(update={"data_bindings": [
            DataBinding(binding_id="b1", source=NodeOutputSource(node_id="T1", field="doc"),
                        target=DataTarget(node_id="T2", field="doc")),
        ]})

        report = validate_workflow(ok, [])

        self.assertNotIn("TYPE_MISMATCH", codes(report))

        unknown = workflow.model_copy(update={"nodes": [
            node.model_copy(update={"outputs": [Port(port="result", fields=["doc"],
                                                           field_types={"doc": "blob"})]}) if node.node_id == "T1" else node
            for node in workflow.nodes]})
        unknown_report = validate_workflow(unknown, [])

        self.assertIn("INVALID_NODE_CONFIG", codes(unknown_report))
        self.assertTrue(any("未知类型" in issue.message for issue in unknown_report.errors))

    def test_definition_execution_policy_range_is_checked(self) -> None:
        workflow = compile_workflow(proposal(task("T1")))
        broken = workflow.model_copy(update={"execution_policy": {"timeout_s": 0, "retry": 9, "max_steps": 0}})

        report = validate_workflow(broken, [])

        self.assertIn("INVALID_EXECUTION_POLICY", codes(report))
        messages = " ".join(item.message for item in report.errors)
        self.assertIn("timeout_s", messages)
        self.assertIn("retry", messages)
        self.assertIn("max_steps", messages)

    def test_node_permission_must_be_known_and_unique(self) -> None:
        workflow = compile_workflow(proposal(task("T1")))
        duplicated = workflow.model_copy(update={"nodes": [
            node.model_copy(update={"execution_policy": ExecutionPolicy(permission=["fs_read", "fs_read"])})
            if node.node_id == "T1" else node
            for node in workflow.nodes]})

        report = validate_workflow(duplicated, [])

        self.assertIn("INVALID_EXECUTION_POLICY", codes(report))
        self.assertTrue(any("重复" in issue.message for issue in report.errors))

        unknown = workflow.model_copy(update={"nodes": [
            node.model_copy(update={"execution_policy": ExecutionPolicy(permission=["shell_exec"])})
            if node.node_id == "T1" else node
            for node in workflow.nodes]})
        unknown_report = validate_workflow(unknown, [])

        self.assertNotIn("INVALID_EXECUTION_POLICY", codes(unknown_report))
        self.assertIn("UNKNOWN_PERMISSION", {item.code.value for item in unknown_report.warnings})


class CodeAndHttpNodeTest(unittest.TestCase):
    """Code / HTTP 节点：类型化契约、端口与必需配置。"""

    def workflow(self, code_config: dict, http_config: dict) -> WorkflowDefinition:
        nodes = [
            StartNode(node_id="start", name="开始", config=StartConfig(), outputs=[Port(port="out")]),
            CodeNode(node_id="C1", name="跑脚本", config=CodeConfig.model_validate(code_config),
                     inputs=[Port(port="in")], outputs=[Port(port="result")]),
            HttpNode(node_id="H1", name="取接口", config=HttpConfig.model_validate(http_config),
                     inputs=[Port(port="in")], outputs=[Port(port="result")]),
            EndNode(node_id="end", name="结束", config=EndConfig(), inputs=[Port(port="in")]),
        ]
        edges = [
            edge("start", "C1", "out", "in"),
            edge("C1", "H1", "result", "in"),
            edge("H1", "end", "result", "in"),
        ]
        return definition(nodes, edges)

    def test_code_and_http_nodes_validate(self) -> None:
        report = validate_workflow(self.workflow(
            {"language": "python", "source": "print(1)"},
            {"method": "GET", "url": "https://example.invalid/status"},
        ), [])

        self.assertTrue(report.valid, [item.code.value for item in report.errors])
        self.assertTrue(report.readiness.structure_valid)
        self.assertTrue(report.readiness.config_complete)

    def test_code_and_http_do_not_require_capability_binding(self) -> None:
        """code/http 由执行器直接运行，没有可挂载能力，不应永远提示未接线。"""

        report = validate_workflow(self.workflow(
            {"language": "python", "source": "print(1)"},
            {"method": "GET", "url": "https://example.invalid/status"},
        ), [], executor_available=True)

        self.assertEqual(report.warnings, [])
        self.assertTrue(report.readiness.execution_ready)

    def test_invalid_code_and_http_config_is_rejected_by_contract(self) -> None:
        """类型化契约在入口就挡住非法语言与方法，不让脏配置进入工作流。"""

        with self.assertRaises(ValidationError):
            CodeConfig.model_validate({"language": "ruby", "source": "puts 1"})
        with self.assertRaises(ValidationError):
            HttpConfig.model_validate({"method": "TRACE", "url": "https://example.invalid"})

    def test_registry_exposes_code_and_http_specs(self) -> None:
        code = NODE_SPECS[NodeType.CODE]
        http = NODE_SPECS[NodeType.HTTP]

        self.assertEqual(code.input_ports, ["in"])
        self.assertEqual(code.output_ports, ["result"])
        self.assertEqual(sorted(code.config_schema["required"]), ["language", "source"])
        self.assertEqual(sorted(http.config_schema["required"]), ["method", "url"])
        self.assertEqual(http.execution_support, ExecutionSupport.DECLARED)


class LoopNodeTest(unittest.TestCase):
    """有界循环：循环体是模块，不产生回边；for_each 必须声明输入字段。"""

    def loop(self, **config) -> LoopNode:
        return LoopNode(node_id="L1", name="循环", config=LoopConfig(**config),
                        inputs=[Port(port="in")], outputs=[Port(port="result")])

    def workflow(self, loop_node: LoopNode | None = None, *, modules=None) -> WorkflowDefinition:
        nodes = [
            StartNode(node_id="start", name="开始", config=StartConfig(), outputs=[Port(port="out")]),
            loop_node or self.loop(module_id="mod-build"),
            EndNode(node_id="end", name="结束", config=EndConfig(), inputs=[Port(port="in")]),
        ]
        edges = [edge("start", "L1", "out", "in"), edge("L1", "end", "result", "in")]
        return definition(nodes, edges, modules=[module("mod-build")] if modules is None else modules)

    def test_loop_over_module_validates_and_counts_as_module_entry(self) -> None:
        report = validate_workflow(self.workflow())

        self.assertTrue(report.valid, [item.code.value for item in report.errors])
        self.assertNotIn("UNREFERENCED_MODULE", {item.code.value for item in report.warnings})
        self.assertTrue(report.readiness.execution_ready)

    def test_loop_referencing_missing_module_is_rejected(self) -> None:
        report = validate_workflow(self.workflow(modules=[]))

        self.assertIn("MODULE_REF_MISSING", codes(report))

    def test_for_each_loop_requires_item_field(self) -> None:
        report = validate_workflow(self.workflow(self.loop(module_id="mod-build", mode="for_each")))

        self.assertIn("INVALID_NODE_CONFIG", codes(report))
        issue = next(item for item in report.errors if "item_field" in item.message)
        self.assertEqual(issue.path, "/nodes/1/config/item_field")

    def test_loop_inside_module_is_rejected_as_nested(self) -> None:
        nested = module(
            "mod-x",
            nodes=[START_PAYLOAD,
                   {"node_id": "L2", "type": "loop", "name": "循环",
                    "config": {"module_id": "mod-build"}},
                   END_PAYLOAD],
            edges=[edge_payload("start", "L2", "out", "in"),
                   edge_payload("L2", "end", "result", "in")],
        )
        workflow = definition(
            [StartNode(node_id="start", name="开始", config=StartConfig(), outputs=[Port(port="out")]),
             subflow_node("mod-x"),
             EndNode(node_id="end", name="结束", config=EndConfig(), inputs=[Port(port="in")])],
            [edge("start", "mod-x", "out", "in"), edge("mod-x", "end")],
            modules=[nested, module("mod-build")],
        )
        report = validate_workflow(workflow)

        self.assertIn("MODULE_NESTED", codes(report))
        issue = next(item for item in report.errors if item.code.value == "MODULE_NESTED")
        self.assertEqual(issue.task_ids, ["L2"])


class MultiAgentAndKnowledgeNodeTest(unittest.TestCase):
    """扩展节点：多 Agent 协同与知识检索的契约、挂载白名单与未接线判定。"""

    def workflow(self, *, resources=()) -> WorkflowDefinition:
        nodes = [
            StartNode(node_id="start", name="开始", config=StartConfig(), outputs=[Port(port="out")]),
            MultiAgentNode(
                node_id="M1", name="协同实现",
                config=MultiAgentConfig(instruction="拆分并实现登录模块",
                                        agent_refs=["planner", "coder"], coordinator_ref="planner"),
                inputs=[Port(port="in")], outputs=[Port(port="result")],
            ),
            KnowledgeRetrievalNode(
                node_id="K1", name="查团队规范",
                config=KnowledgeRetrievalConfig(knowledge_ref="team-wiki",
                                                query_template="登录规范 {topic}"),
                inputs=[Port(port="in")], outputs=[Port(port="data")],
            ),
            EndNode(node_id="end", name="结束", config=EndConfig(), inputs=[Port(port="in")]),
        ]
        edges = [
            edge("start", "M1", "out", "in"),
            edge("M1", "K1", "result", "in"),
            edge("K1", "end", "data", "in"),
        ]
        return definition(nodes, edges, resources=resources)

    def capabilities(self) -> CapabilityRegistry:
        return CapabilityRegistry([
            CapabilityRef(ref="planner", kind="agent", label="Planner"),
            CapabilityRef(ref="coder", kind="agent", label="Coder"),
            CapabilityRef(ref="team-wiki", kind="knowledge", label="Team Wiki"),
        ])

    def wired(self) -> list[ResourceBinding]:
        return [
            ResourceBinding(binding_id="r1", node_id="M1", kind="agent", ref="planner"),
            ResourceBinding(binding_id="r2", node_id="M1", kind="agent", ref="coder"),
            ResourceBinding(binding_id="r3", node_id="K1", kind="knowledge", ref="team-wiki"),
        ]

    def test_typed_configs_validate(self) -> None:
        report = validate_workflow(self.workflow(resources=self.wired()),
                                   capabilities=self.capabilities())

        self.assertTrue(report.valid, [item.code.value for item in report.errors])
        self.assertTrue(report.readiness.structure_valid)
        self.assertTrue(report.readiness.config_complete)

    def test_wired_workflow_is_runnable_with_executor(self) -> None:
        report = validate_workflow(self.workflow(resources=self.wired()),
                                   capabilities=self.capabilities(), executor_available=True)

        self.assertTrue(report.readiness.execution_ready)

    def test_unwired_new_nodes_keep_the_workflow_as_draft(self) -> None:
        report = validate_workflow(self.workflow(), capabilities=self.capabilities())

        self.assertTrue(report.valid)
        self.assertFalse(report.readiness.execution_ready)
        self.assertEqual([item.code.value for item in report.warnings], ["EXECUTOR_NOT_WIRED"])

    def test_knowledge_ref_must_be_registered(self) -> None:
        configured = CapabilityRegistry([CapabilityRef(ref="other-wiki", kind="knowledge", label="Other")])
        report = validate_workflow(self.workflow(resources=self.wired()), capabilities=configured)

        self.assertIn("INVALID_RESOURCE_BINDING", codes(report))

    def test_knowledge_binding_is_rejected_on_multi_agent_node(self) -> None:
        resources = [ResourceBinding(binding_id="r1", node_id="M1", kind="knowledge", ref="team-wiki")]
        report = validate_workflow(self.workflow(resources=resources), capabilities=self.capabilities())

        self.assertIn("INVALID_RESOURCE_BINDING", codes(report))

    def test_multi_agent_requires_at_least_one_agent(self) -> None:
        with self.assertRaises(ValidationError):
            MultiAgentConfig(instruction="协同实现", agent_refs=[])


if __name__ == "__main__":
    unittest.main()


def test_binding_target_field_must_be_declared_on_input_port() -> None:
    """P3：节点声明输入字段后，绑定目标必须是已声明字段。"""

    workflow = compile_workflow(proposal(task("T1")))
    target = next(node for node in workflow.nodes if node.node_id == "T1")
    target.inputs = [Port(port="in", fields=["requirements"])]
    definition = workflow.model_copy(update={
        "data_bindings": [
            DataBinding(
                binding_id="b1",
                source=SpecFieldSource(pointer="/requirements"),
                target=DataTarget(node_id="T1", field="unknown"),
            )
        ],
    })

    report = validate_workflow(definition, [])

    assert "INVALID_BINDING" in codes(report)
    assert any("未声明输入字段 unknown" in issue.message for issue in report.errors)


def test_binding_target_stays_lenient_without_declared_input_fields() -> None:
    """未声明输入字段时保持 P1 行为，避免旧草稿被新规则误伤。"""

    workflow = compile_workflow(proposal(task("T1")))
    definition = workflow.model_copy(update={
        "data_bindings": [
            DataBinding(
                binding_id="b1",
                source=SpecFieldSource(pointer="/requirements"),
                target=DataTarget(node_id="T1", field="input"),
            )
        ],
    })

    report = validate_workflow(definition, [])

    assert "INVALID_BINDING" not in codes(report)


def condition_definition(expression: str, *, field_types=None, inputs=()):
    """start → L1 → condition → end，两条分支都到 end，便于单独观察表达式缺陷。"""

    fields = list((field_types or {}).keys())
    nodes = [
        StartNode(node_id="start", name="开始", config=StartConfig(), outputs=[Port(port="out")]),
        LLMNode(node_id="L1", name="生成", config=LLMConfig(model_ref="m", prompt_template="p"),
                inputs=[Port(port="in")],
                outputs=[Port(port="result", fields=fields, field_types=field_types or {})]),
        ConditionNode(node_id="C1", name="条件", config=ConditionConfig(expression=expression),
                      inputs=[Port(port="in")], outputs=[Port(port="true"), Port(port="false")]),
        EndNode(node_id="end", name="结束", config=EndConfig(), inputs=[Port(port="in")]),
    ]
    edges = [
        edge("start", "L1", "out", "in"),
        edge("L1", "C1", "result", "in"),
        edge("C1", "end", "true", "in"),
        edge("C1", "end", "false", "in"),
    ]
    return definition(nodes, edges, inputs=inputs)


def test_condition_expression_rejects_undeclared_input() -> None:
    report = validate_workflow(condition_definition("inputs.missing == true"))

    assert "INVALID_BINDING" in codes(report)
    assert any("inputs.missing" in issue.message for issue in report.errors)


def test_condition_expression_accepts_declared_input() -> None:
    declared = [WorkflowInput(id="ok", name="是否通过", kind="parameter")]
    report = validate_workflow(condition_definition("inputs.ok == true", inputs=declared))

    assert "INVALID_BINDING" not in codes(report)
    assert "TYPE_MISMATCH" not in codes(report)


def test_condition_expression_checks_node_output_fields() -> None:
    report = validate_workflow(condition_definition(
        "L1.unknown > 1", field_types={"score": "number"},
    ))
    assert "INVALID_BINDING" in codes(report)
    assert any("L1 未产出的字段 unknown" in issue.message for issue in report.errors)

    mismatched = validate_workflow(condition_definition(
        "L1.score > 3", field_types={"score": "text"},
    ))
    assert "TYPE_MISMATCH" in codes(mismatched)

    compatible = validate_workflow(condition_definition(
        "L1.score >= 0.5", field_types={"score": "number"},
    ))
    assert "INVALID_BINDING" not in codes(compatible)
    assert "TYPE_MISMATCH" not in codes(compatible)


def test_condition_expression_rejects_unknown_namespace() -> None:
    report = validate_workflow(condition_definition("runtime.flag == true"))

    assert "INVALID_BINDING" in codes(report)
    assert any("未知命名空间 runtime" in issue.message for issue in report.errors)
