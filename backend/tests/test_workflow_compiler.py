"""旧任务规划 → 工作流定义的确定性转换验收（P1 兼容层）。"""

from __future__ import annotations

import support  # noqa: F401  先完成路径引导

import unittest
from uuid import uuid4

from flowstudio_contracts.tasks import TaskProposal
from flowstudio_contracts.workflow_nodes import WorkflowType
from support import spec_input, task, task_input

from app.domain.workflow_compiler import compile_plan_tasks, compile_workflow
from app.domain.workflow_validation import validate_workflow


def proposal(*tasks) -> TaskProposal:
    return TaskProposal(schema_version="1.0", tasks=list(tasks), blocking_questions=[])


class CompileWorkflowTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tasks = [
            task("T01", stage="design", category="design", role="architect", requirements=("R-01",)),
            task("T02", dependencies=("T01",), requirements=("R-02",),
                 inputs=(task_input("T01", "D-T01"),)),
            task("T03", dependencies=("T01", "T02"), requirements=("R-03",),
                 inputs=(spec_input("R-03"), task_input("T02", "D-T02"))),
        ]
        self.spec_revision = uuid4()

    def test_tasks_become_task_nodes_between_start_and_end(self) -> None:
        workflow = compile_workflow(proposal(*self.tasks), spec_revision_id=self.spec_revision)

        self.assertEqual([node.node_id for node in workflow.nodes], ["start", "T01", "T02", "T03", "end"])
        self.assertEqual([node.type.value for node in workflow.nodes], ["start", "task", "task", "task", "end"])
        self.assertEqual(workflow.spec_revision_id, self.spec_revision)
        self.assertEqual(workflow.workflow_type.value, "software_development")

    def test_workflow_type_is_part_of_identity(self) -> None:
        development = compile_workflow(proposal(*self.tasks), spec_revision_id=self.spec_revision)
        runtime = compile_workflow(
            proposal(*self.tasks), spec_revision_id=self.spec_revision,
            workflow_type=WorkflowType.APPLICATION_RUNTIME,
        )

        self.assertEqual(runtime.workflow_type.value, "application_runtime")
        self.assertNotEqual(runtime.workflow_id, development.workflow_id)
        # 类型只影响执行语义与身份，任务图本身一致。
        self.assertEqual(
            [node.model_dump(mode="json") for node in runtime.nodes],
            [node.model_dump(mode="json") for node in development.nodes],
        )

    def test_dependencies_become_control_edges(self) -> None:
        workflow = compile_workflow(proposal(*self.tasks))
        pairs = {(edge.source_node_id, edge.target_node_id) for edge in workflow.edges}

        self.assertEqual(pairs, {
            ("start", "T01"),
            ("T01", "T02"),
            ("T01", "T03"),
            ("T02", "T03"),
            ("T03", "end"),
        })
        self.assertTrue(all(edge.source_port and edge.target_port for edge in workflow.edges))

    def test_task_semantics_are_preserved(self) -> None:
        workflow = compile_workflow(proposal(*self.tasks))
        nodes = {node.node_id: node for node in workflow.nodes}

        for original in self.tasks:
            node = nodes[original.task_id]
            self.assertEqual(node.task_refs, [original.task_id])
            self.assertEqual(node.requirement_refs, original.source_requirement_ids)
            self.assertEqual(node.config.acceptance_criteria, original.acceptance_criteria)
            self.assertEqual([item.id for item in node.config.deliverables], [item.id for item in original.deliverables])
            self.assertEqual(node.config.assigned_role, original.assigned_role)

    def test_no_task_is_guessed_into_agent_or_llm(self) -> None:
        workflow = compile_workflow(proposal(*self.tasks))

        self.assertEqual({node.type.value for node in workflow.nodes}, {"start", "task", "end"})
        self.assertEqual(workflow.resource_bindings, [])

    def test_task_inputs_become_data_bindings(self) -> None:
        workflow = compile_workflow(proposal(*self.tasks))
        bindings = {(item.target.node_id, item.target.field): item.source for item in workflow.data_bindings}

        source = bindings[("T02", "input")]
        self.assertEqual(source.kind, "node_output")
        self.assertEqual((source.node_id, source.field), ("T01", "D-T01"))
        self.assertEqual(bindings[("T03", "requirements")].kind, "spec_field")

    def test_compilation_is_deterministic(self) -> None:
        first = compile_workflow(proposal(*self.tasks), spec_revision_id=self.spec_revision)
        second = compile_workflow(proposal(*self.tasks), spec_revision_id=self.spec_revision)
        other = compile_workflow(proposal(*reversed(self.tasks)), spec_revision_id=self.spec_revision)

        self.assertEqual(first.workflow_id, second.workflow_id)
        self.assertNotEqual(first.workflow_id, other.workflow_id)

    def test_plan_tasks_compile_like_a_proposal(self) -> None:
        from_proposal = compile_workflow(proposal(*self.tasks))
        from_plan = compile_plan_tasks(self.tasks)

        self.assertEqual(from_plan.workflow_id, from_proposal.workflow_id)
        self.assertEqual([node.node_id for node in from_plan.nodes], [node.node_id for node in from_proposal.nodes])

    def test_empty_plan_still_yields_connected_workflow(self) -> None:
        workflow = compile_plan_tasks([])
        report = validate_workflow(workflow)

        self.assertEqual([node.type.value for node in workflow.nodes], ["start", "end"])
        self.assertTrue(report.readiness.structure_valid)


class CompileCoverageTest(unittest.TestCase):
    def test_compiled_workflow_validates_against_its_requirements(self) -> None:
        tasks = [
            task("A", requirements=("R-01",)),
            task("B", dependencies=("A",), requirements=("R-02",)),
        ]
        workflow = compile_workflow(proposal(*tasks))
        report = validate_workflow(workflow, ["R-01", "R-02"])

        self.assertTrue(report.valid, [item.code for item in report.errors])
        self.assertTrue(report.readiness.structure_valid)
        self.assertTrue(report.readiness.config_complete)
        self.assertFalse(report.readiness.execution_ready)
        self.assertEqual(report.coverage.uncovered_ids, [])


def staged_tasks() -> list:
    """9 个任务、3 个阶段，且存在跨阶段依赖与跨阶段数据流。"""

    return [
        task("D01", stage="design", role="architect", requirements=("R-01",)),
        task("D02", stage="design", dependencies=("D01",), requirements=("R-02",),
             inputs=(task_input("D01", "D-D01"),)),
        task("D03", stage="design", dependencies=("D02",), requirements=("R-03",)),
        task("B01", stage="build", dependencies=("D03",), requirements=("R-04",),
             inputs=(task_input("D03", "D-D03"),)),
        task("B02", stage="build", dependencies=("B01",), requirements=("R-05",)),
        task("B03", stage="build", dependencies=("B02",), requirements=("R-06",)),
        task("Q01", stage="verify", dependencies=("B03",), requirements=("R-07",),
             inputs=(task_input("B03", "D-B03"),)),
        task("Q02", stage="verify", dependencies=("Q01",), requirements=("R-08",)),
        task("Q03", stage="verify", dependencies=("Q02",), requirements=("R-09",)),
    ]


class ModularCompileTest(unittest.TestCase):
    """任务数超过阈值时折叠成「主工作流 → 模块」，而不是一次铺开上百个节点。"""

    def setUp(self) -> None:
        self.tasks = staged_tasks()

    def test_large_plan_becomes_start_modules_end(self) -> None:
        workflow = compile_workflow(proposal(*self.tasks))

        self.assertEqual([node.node_id for node in workflow.nodes],
                         ["start", "mod-design", "mod-build", "mod-verify", "end"])
        self.assertEqual([node.type.value for node in workflow.nodes],
                         ["start", "subflow", "subflow", "subflow", "end"])
        self.assertEqual([module.module_id for module in workflow.modules],
                         ["mod-design", "mod-build", "mod-verify"])

    def test_main_canvas_does_not_grow_with_task_count(self) -> None:
        small = compile_workflow(proposal(*self.tasks[:8]))
        large = compile_workflow(proposal(*self.tasks))

        self.assertLessEqual(len(small.nodes), 10)
        self.assertLessEqual(len(large.nodes), 5)

    def test_each_module_holds_its_stage_tasks_with_start_and_end(self) -> None:
        workflow = compile_workflow(proposal(*self.tasks))
        design = next(module for module in workflow.modules if module.module_id == "mod-design")

        self.assertEqual([node.node_id for node in design.nodes], ["start", "D01", "D02", "D03", "end"])
        self.assertEqual([node.type.value for node in design.nodes],
                         ["start", "task", "task", "task", "end"])
        self.assertEqual(design.task_refs, ["D01", "D02", "D03"])
        self.assertEqual({item.task_id for item in self.tasks[:3]}, set(design.task_refs))

    def test_cross_stage_dependency_becomes_module_edge_and_binding(self) -> None:
        workflow = compile_workflow(proposal(*self.tasks))
        pairs = {(edge.source_node_id, edge.target_node_id) for edge in workflow.edges}

        self.assertEqual(pairs, {
            ("start", "mod-design"),
            ("mod-design", "mod-build"),
            ("mod-build", "mod-verify"),
            ("mod-verify", "end"),
        })
        cross = {(item.target.node_id, item.source.node_id, item.source.field)
                 for item in workflow.data_bindings}
        self.assertIn(("mod-build", "mod-design", "D-D03"), cross)
        self.assertIn(("mod-verify", "mod-build", "D-B03"), cross)

    def test_module_bindings_stay_inside_the_module(self) -> None:
        workflow = compile_workflow(proposal(*self.tasks))
        design = next(module for module in workflow.modules if module.module_id == "mod-design")

        self.assertEqual([(item.target.node_id, item.target.field) for item in design.data_bindings],
                         [("D02", "input")])
        self.assertEqual(design.data_bindings[0].source.node_id, "D01")

    def test_modular_workflow_passes_validation_and_coverage(self) -> None:
        workflow = compile_workflow(proposal(*self.tasks))
        report = validate_workflow(workflow, [f"R-0{index}" for index in range(1, 10)])

        self.assertTrue(report.valid, [item.code.value for item in report.errors])
        self.assertTrue(report.readiness.structure_valid)
        self.assertTrue(report.readiness.config_complete)
        self.assertEqual(report.coverage.uncovered_ids, [])

    def test_module_scopes_report_their_own_unwired_nodes(self) -> None:
        workflow = compile_workflow(proposal(*self.tasks))
        report = validate_workflow(workflow, [f"R-0{index}" for index in range(1, 10)])

        self.assertEqual({item.code.value for item in report.warnings}, {"EXECUTOR_NOT_WIRED"})
        self.assertEqual(len(report.warnings), 3)
        self.assertEqual([item.path for item in report.warnings],
                         ["/modules/0", "/modules/1", "/modules/2"])
        self.assertFalse(report.readiness.execution_ready)

    def test_threshold_can_force_flat_compilation(self) -> None:
        workflow = compile_workflow(proposal(*self.tasks), max_inline_tasks=100)

        self.assertEqual(workflow.modules, [])
        self.assertEqual(workflow.nodes[0].type.value, "start")
        self.assertEqual(workflow.nodes[-1].type.value, "end")
        self.assertEqual({node.type.value for node in workflow.nodes}, {"start", "task", "end"})

    def test_oversized_stage_is_split_into_numbered_modules(self) -> None:
        workflow = compile_workflow(proposal(*self.tasks), max_module_tasks=2)

        module_ids = [module.module_id for module in workflow.modules]
        self.assertEqual(module_ids, ["mod-design-1", "mod-design-2",
                                      "mod-build-1", "mod-build-2",
                                      "mod-verify-1", "mod-verify-2"])
        self.assertIn("build (1/2)", [module.name for module in workflow.modules])
        for module in workflow.modules:
            self.assertLessEqual(len(module.task_refs), 2)
        report = validate_workflow(workflow, [f"R-0{index}" for index in range(1, 10)])
        self.assertTrue(report.valid, [item.code.value for item in report.errors])

    def test_modular_compilation_is_deterministic(self) -> None:
        first = compile_workflow(proposal(*self.tasks))
        second = compile_workflow(proposal(*self.tasks))
        reversed_order = compile_workflow(proposal(*reversed(self.tasks)))

        self.assertEqual(first.workflow_id, second.workflow_id)
        self.assertEqual([module.module_id for module in first.modules],
                         [module.module_id for module in second.modules])
        self.assertNotEqual(first.workflow_id, reversed_order.workflow_id)

    def test_compile_rejects_non_positive_thresholds(self) -> None:
        with self.assertRaises(ValueError):
            compile_workflow(proposal(*self.tasks), max_inline_tasks=0)
        with self.assertRaises(ValueError):
            compile_workflow(proposal(*self.tasks), max_module_tasks=0)
