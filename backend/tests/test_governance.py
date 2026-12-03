"""C5 治理单元测试：角色门禁、阶段准入退出、可执行性风险。"""

from __future__ import annotations

import unittest

import support  # noqa: F401  (路径引导必须先导入)
from flowstudio_contracts import (
    AssumptionImpact,
    ExecutabilityRiskKind,
    IssueCode,
    RiskSeverity,
    StageGatePolicy,
    StageGateState,
    Task,
)
from flowstudio_contracts.governance import StageRoleRule
from flowstudio_contracts.tasks import EstimatedEffort
from flowstudio_orchestration import graph_issues
from flowstudio_orchestration.governance import (
    assess_executability,
    evaluate_stage_gates,
    validate_stage_roles,
)
from flowstudio_orchestration.scheduling import compute_schedule
from support import assumption, task


def gate_policy(stages, rules=None, ratio=1.0) -> StageGatePolicy:
    return StageGatePolicy(
        schema_version="1.0",
        rules_version="1.0",
        stage_order=list(stages),
        rules=list(rules or []),
        min_completion_ratio=ratio,
    )


def timed(task_id: str, hours: float, **kwargs) -> Task:
    effort = EstimatedEffort(min_hours=hours, max_hours=hours, basis="测试估算", is_estimate=True)
    return support.task(task_id, **kwargs).model_copy(update={"estimated_effort": effort})


class StageRoleValidationTest(unittest.TestCase):
    def test_unknown_stage_is_reported(self):
        issues = validate_stage_roles(
            [support.task("A", stage="unknown")],
            gate_policy(("design", "build")),
        )
        self.assertEqual([item.code for item in issues], [IssueCode.INVALID_STAGE])

    def test_role_outside_allowlist_is_reported(self):
        policy = gate_policy(("build",), [StageRoleRule(stage_id="build", allowed_roles=["backend"])])
        issues = validate_stage_roles([support.task("A", stage="build", role="frontend")], policy)
        self.assertEqual([item.code for item in issues], [IssueCode.INVALID_ROLE])

    def test_missing_required_role_is_unsatisfiable(self):
        policy = gate_policy(
            ("build",),
            [StageRoleRule(stage_id="build", allowed_roles=["backend", "tester"], required_roles=["tester"])],
        )
        issues = validate_stage_roles([support.task("A", stage="build", role="backend")], policy)
        self.assertEqual([item.code for item in issues], [IssueCode.POLICY_UNSATISFIABLE])

    def test_covered_required_role_passes(self):
        policy = gate_policy(
            ("build",),
            [StageRoleRule(stage_id="build", allowed_roles=["backend", "tester"], required_roles=["tester"])],
        )
        tasks = [
            support.task("A", stage="build", role="backend"),
            support.task("B", stage="build", role="tester"),
        ]
        self.assertEqual(validate_stage_roles(tasks, policy), [])


class StageGateTest(unittest.TestCase):
    def setUp(self):
        self.policy = gate_policy(("design", "build", "verify"))
        self.tasks = [
            support.task("D1", stage="design"),
            support.task("B1", stage="build"),
            support.task("B2", stage="build"),
            support.task("V1", stage="verify"),
        ]

    def test_first_stage_without_progress_is_not_started(self):
        report = evaluate_stage_gates(self.tasks, [], self.policy)
        self.assertIs(report.stages[0].state, StageGateState.NOT_STARTED)
        self.assertEqual(report.active_stage_id, "design")
        self.assertFalse(report.all_stages_passed)

    def test_partial_progress_makes_stage_active(self):
        report = evaluate_stage_gates(self.tasks, ["D1"], self.policy)
        self.assertIs(report.stages[0].state, StageGateState.COMPLETED)
        self.assertIs(report.stages[1].state, StageGateState.NOT_STARTED)
        report = evaluate_stage_gates(self.tasks, ["D1", "B1"], self.policy)
        self.assertIs(report.stages[1].state, StageGateState.ACTIVE)
        self.assertEqual(report.active_stage_id, "build")

    def test_later_stage_is_blocked_by_unfinished_predecessor(self):
        report = evaluate_stage_gates(self.tasks, ["B1"], self.policy)
        self.assertIs(report.stages[0].state, StageGateState.NOT_STARTED)
        self.assertIs(report.stages[1].state, StageGateState.BLOCKED)
        self.assertIs(report.stages[2].state, StageGateState.BLOCKED)

    def test_all_completed_passes_everything(self):
        report = evaluate_stage_gates(self.tasks, ["D1", "B1", "B2", "V1"], self.policy)
        self.assertTrue(report.all_stages_passed)
        self.assertIsNone(report.active_stage_id)

    def test_completion_ratio_threshold_is_respected(self):
        lenient = gate_policy(("design", "build"), ratio=0.5)
        tasks = [support.task("D1", stage="design"), support.task("B1", stage="build")]
        report = evaluate_stage_gates(tasks, ["D1"], lenient)
        self.assertIs(report.stages[1].state, StageGateState.NOT_STARTED)

    def test_declared_stage_without_tasks_does_not_pass_silently(self):
        tasks = [support.task("D1", stage="design"), support.task("B1", stage="build")]
        report = evaluate_stage_gates(tasks, ["D1", "B1"], self.policy)
        verify = report.stages[2]

        self.assertEqual(verify.total_tasks, 0)
        self.assertEqual(verify.completion_ratio, 0.0)
        self.assertIs(verify.state, StageGateState.NOT_STARTED)
        self.assertEqual(report.active_stage_id, "verify")
        self.assertFalse(report.all_stages_passed)
        self.assertIn("POLICY_UNSATISFIABLE", [item.code.value for item in report.issues])


class ExecutabilityTest(unittest.TestCase):
    def test_role_overload_is_flagged(self):
        tasks = [
            timed("A", 10, role="backend"),
            timed("B", 10, role="backend", dependencies=("A",)),
            timed("C", 10, role="backend", dependencies=("B",)),
            timed("D", 10, role="backend", dependencies=("C",)),
            timed("E", 10, role="backend", dependencies=("D",)),
        ]
        report = assess_executability(tasks, compute_schedule(tasks))
        kinds = {risk.kind for risk in report.risks}
        self.assertIn(ExecutabilityRiskKind.ROLE_OVERLOAD, kinds)

    def test_critical_assumption_blocks_feasibility(self):
        tasks = [
            timed("A", 2, assumptions=(assumption("S1", impact=AssumptionImpact.CRITICAL),)),
            timed("B", 2, dependencies=("A",)),
        ]
        report = assess_executability(tasks, compute_schedule(tasks))
        self.assertFalse(report.feasible)
        self.assertIn(ExecutabilityRiskKind.CRITICAL_ASSUMPTION_ON_PATH, {risk.kind for risk in report.risks})

    def test_unestimated_critical_task_is_medium_risk(self):
        tasks = [support.task("A"), support.task("B", dependencies=("A",))]
        report = assess_executability(tasks, compute_schedule(tasks))
        self.assertTrue(report.feasible)
        self.assertIn(
            ExecutabilityRiskKind.UNESTIMATED_CRITICAL_TASK,
            {risk.kind for risk in report.risks},
        )

    def test_wide_batch_is_flagged(self):
        tasks = [timed(f"T{index}", 1) for index in range(6)]
        report = assess_executability(tasks, compute_schedule(tasks))
        self.assertIn(ExecutabilityRiskKind.WIDE_PARALLEL_BATCH, {risk.kind for risk in report.risks})

    def test_long_critical_path_is_medium(self):
        tasks = [timed("A", 50), timed("B", 50, dependencies=("A",))]
        report = assess_executability(tasks, compute_schedule(tasks))
        risks = [risk for risk in report.risks if risk.kind is ExecutabilityRiskKind.CRITICAL_PATH_LONG]
        self.assertEqual(len(risks), 1)
        self.assertIs(risks[0].severity, RiskSeverity.MEDIUM)

    def test_wide_batch_risk_lists_widest_batch(self):
        tasks = [timed(f"T{index}", 1) for index in range(6)]
        report = assess_executability(tasks, compute_schedule(tasks))
        risk = next(item for item in report.risks if item.kind is ExecutabilityRiskKind.WIDE_PARALLEL_BATCH)
        self.assertEqual(sorted(risk.task_ids), [f"T{index}" for index in range(6)])

    def test_cycle_makes_plan_infeasible(self):
        tasks = [support.task("A", dependencies=("B",)), support.task("B", dependencies=("A",))]
        report = assess_executability(tasks, compute_schedule(tasks), issues=graph_issues(tasks))

        self.assertFalse(report.feasible)
        invalid = [risk for risk in report.risks if risk.kind is ExecutabilityRiskKind.INVALID_GRAPH]
        self.assertEqual(len(invalid), 1)
        self.assertIs(invalid[0].severity, RiskSeverity.HIGH)
        self.assertEqual(sorted(invalid[0].task_ids), ["A", "B"])

    def test_cycle_is_infeasible_even_without_issue_context(self):
        tasks = [support.task("A", dependencies=("B",)), support.task("B", dependencies=("A",))]
        report = assess_executability(tasks, compute_schedule(tasks))
        self.assertFalse(report.feasible)
        self.assertIn("CYCLE", report.risks[0].message)

    def test_missing_dependency_makes_plan_infeasible(self):
        tasks = [support.task("A"), support.task("B", dependencies=("Z",))]
        report = assess_executability(tasks, compute_schedule(tasks), issues=graph_issues(tasks))

        self.assertFalse(report.feasible)
        invalid = [risk for risk in report.risks if risk.kind is ExecutabilityRiskKind.INVALID_GRAPH]
        self.assertEqual(len(invalid), 1)
        self.assertIn("MISSING_DEPENDENCY", invalid[0].message)
        self.assertEqual(invalid[0].task_ids, ["B"])

    def test_large_role_overload_lists_every_task(self):
        # 回归：此前 task_ids 上限沿用 200，300 个同角色任务会触发契约校验异常。
        tasks = [support.task(f"T{index:03d}") for index in range(300)]
        report = assess_executability(tasks, compute_schedule(tasks), issues=graph_issues(tasks))

        self.assertFalse(report.feasible)
        overload = [risk for risk in report.risks if risk.kind is ExecutabilityRiskKind.ROLE_OVERLOAD]
        self.assertEqual(len(overload), 1)
        self.assertEqual(len(overload[0].task_ids), 300)


if __name__ == "__main__":
    unittest.main()
