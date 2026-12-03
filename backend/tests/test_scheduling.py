"""C4 调度分析单元测试：工期解析、CPM、冗余边、版本差异、环定位、规模边界。"""

from __future__ import annotations

import unittest

import support  # noqa: F401  (路径引导必须先导入)
from flowstudio_contracts import EffortSource, Task, TaskChangeKind
from flowstudio_contracts.constants import MAX_ANALYSIS_TASKS, MAX_ISSUE_REFS
from flowstudio_contracts.tasks import EstimatedEffort
from flowstudio_orchestration import OrchestrationLimitError, cycle_issue, scan_dependencies
from flowstudio_orchestration.scheduling import (
    compute_schedule,
    diff_plans,
    estimate_task_hours,
    find_redundant_dependencies,
    graph_issues,
    topological_order,
)
from support import task


def effort(low: float, high: float) -> EstimatedEffort:
    return EstimatedEffort(min_hours=low, max_hours=high, basis="测试估算", is_estimate=True)


def timed(task_id: str, hours: float, **kwargs) -> Task:
    return support.task(task_id, **kwargs).model_copy(update={"estimated_effort": effort(hours, hours)})


def closure_layers(count: int, width: int) -> list[Task]:
    """层内并行，每个任务依赖前面所有层的全部任务：跨层边全是冗余边。

    count=100, width=10 时共 4500 条边，其中相邻层的 900 条保留、3600 条冗余，
    足以触发明细截断（上限 1000）。单任务依赖数 90，未超过契约的 99。
    """
    tasks: list[Task] = []
    for index in range(count):
        layer = index // width
        dependencies = tuple(f"T{n}" for n in range(layer * width))
        tasks.append(task(f"T{index}", dependencies=dependencies))
    return tasks


class EstimateHoursTest(unittest.TestCase):
    def test_declared_range_uses_midpoint(self):
        item = support.task("A").model_copy(update={"estimated_effort": effort(2, 6)})
        hours, source = estimate_task_hours(item)
        self.assertEqual(hours, 4.0)
        self.assertIs(source, EffortSource.DECLARED)

    def test_missing_effort_is_assumed_and_positive(self):
        hours, source = estimate_task_hours(support.task("A"))
        self.assertIs(source, EffortSource.ASSUMED)
        self.assertGreaterEqual(hours, 1.0)

    def test_assumed_hours_are_capped(self):
        item = support.task("A", dependencies=("D1", "D2", "D3", "D4"))
        hours, source = estimate_task_hours(item, default_hours=39.0)
        self.assertIs(source, EffortSource.ASSUMED)
        self.assertLessEqual(hours, 40.0)


class TopologicalOrderTest(unittest.TestCase):
    def test_cycle_returns_none(self):
        nodes = ["A", "B"]
        children = {"A": ("B",), "B": ("A",)}
        parents = {"A": ("B",), "B": ("A",)}
        self.assertIsNone(topological_order(nodes, children, parents))


class CriticalPathTest(unittest.TestCase):
    def test_linear_chain_accumulates_duration(self):
        tasks = [timed("A", 2), timed("B", 2, dependencies=("A",)), timed("C", 2, dependencies=("B",))]
        report = compute_schedule(tasks)
        self.assertTrue(report.valid)
        self.assertAlmostEqual(report.project_duration_hours, 6.0)
        self.assertEqual(report.critical_path, ["A", "B", "C"])
        self.assertTrue(all(schedule.is_critical for schedule in report.schedules))

    def test_parallel_branches_share_project_duration(self):
        tasks = [
            timed("A", 2),
            timed("B", 3, dependencies=("A",)),
            timed("C", 5, dependencies=("A",)),
            timed("D", 1, dependencies=("B", "C")),
        ]
        report = compute_schedule(tasks)
        self.assertAlmostEqual(report.project_duration_hours, 8.0)
        self.assertEqual(report.critical_path, ["A", "C", "D"])

    def test_shorter_branch_has_float(self):
        tasks = [
            timed("A", 1),
            timed("B", 5, dependencies=("A",)),
            timed("C", 2, dependencies=("A",)),
        ]
        report = compute_schedule(tasks)
        by_id = {schedule.task_id: schedule for schedule in report.schedules}
        self.assertAlmostEqual(by_id["C"].total_float, 3.0)
        self.assertFalse(by_id["C"].is_critical)
        self.assertTrue(by_id["B"].is_critical)

    def test_cycle_marks_report_invalid(self):
        tasks = [timed("A", 1, dependencies=("B",)), timed("B", 1, dependencies=("A",))]
        report = compute_schedule(tasks)
        self.assertFalse(report.valid)
        self.assertEqual(report.critical_path, [])

    def test_role_loads_aggregate_hours(self):
        tasks = [
            timed("A", 2, role="backend"),
            timed("B", 3, role="backend", dependencies=("A",)),
            timed("C", 1, role="frontend", dependencies=("A",)),
        ]
        report = compute_schedule(tasks)
        loads = {load.role: load for load in report.role_loads}
        self.assertEqual(loads["backend"].task_count, 2)
        self.assertAlmostEqual(loads["backend"].total_hours, 5.0)
        self.assertGreater(loads["backend"].critical_hours, 0.0)

    def test_bottlenecks_come_from_critical_path(self):
        tasks = [timed("A", 10), timed("B", 1, dependencies=("A",))]
        report = compute_schedule(tasks)
        self.assertEqual(report.bottleneck_task_ids[0], "A")


class RedundantDependencyTest(unittest.TestCase):
    def test_transitive_edge_is_reported(self):
        tasks = [
            timed("A", 1),
            timed("B", 1, dependencies=("A",)),
            timed("C", 1, dependencies=("A", "B")),
        ]
        report = find_redundant_dependencies(tasks)
        self.assertEqual(len(report.redundant_edges), 1)
        edge = report.redundant_edges[0]
        self.assertEqual((edge.source, edge.target), ("A", "C"))
        self.assertEqual(edge.reachable_via, "B")
        self.assertEqual(edge.path, ["A", "B", "C"])
        self.assertEqual(report.optimized_edge_count, report.total_edges - 1)

    def test_chain_without_shortcut_has_no_redundancy(self):
        tasks = [
            timed("A", 1),
            timed("B", 1, dependencies=("A",)),
            timed("C", 1, dependencies=("B",)),
        ]
        report = find_redundant_dependencies(tasks)
        self.assertEqual(report.redundant_edges, [])

    def test_cycle_yields_empty_report(self):
        tasks = [timed("A", 1, dependencies=("B",)), timed("B", 1, dependencies=("A",))]
        report = find_redundant_dependencies(tasks)
        self.assertEqual(report.redundant_edges, [])
        self.assertFalse(report.truncated)

    def test_dense_graph_truncates_details_but_keeps_true_count(self):
        tasks = closure_layers(100, width=10)
        report = find_redundant_dependencies(tasks)

        self.assertEqual(report.total_edges, 4500)
        self.assertEqual(report.redundant_edge_count, 3600)
        self.assertTrue(report.truncated)
        self.assertEqual(len(report.redundant_edges), MAX_ANALYSIS_TASKS)
        # 保留的是相邻层的 9 × 100 条边，截断不能把这个数算错。
        self.assertEqual(report.optimized_edge_count, 900)

    def test_reported_paths_are_real_edges(self):
        tasks = closure_layers(40, width=10)
        report = find_redundant_dependencies(tasks)
        edges = {(edge.source, edge.target) for edge in scan_dependencies(tasks).edges}

        self.assertTrue(report.redundant_edges)
        for item in report.redundant_edges:
            path = item.path
            self.assertEqual(path[0], item.source)
            self.assertEqual(path[-1], item.target)
            self.assertEqual(path[1], item.reachable_via)
            self.assertGreaterEqual(len(path), 3)
            for left, right in zip(path, path[1:]):
                self.assertIn((left, right), edges, f"{item.source}->{item.target} 的替代路径含不存在的边")


class CycleIssueTest(unittest.TestCase):
    """环定位复用引擎实现：消息不越界、超长环显式拒绝、小环消息保持原样。"""

    def test_small_cycle_message_is_unchanged(self):
        item = cycle_issue(["A", "B", "C", "A"])
        self.assertEqual(item.message, "循环依赖：A → B → C → A")
        self.assertEqual(item.task_ids, ["A", "B", "C"])
        self.assertEqual(len(item.edges), 3)

    def test_long_cycle_message_stays_within_body_limit(self):
        # 200 个 64 字符的 ID 逐个列出远超 BodyText 的 2000 上限。
        nodes = [f"N{index:03d}".ljust(64, "x") for index in range(MAX_ISSUE_REFS)]
        item = cycle_issue([*nodes, nodes[0]])

        self.assertEqual(item.task_ids, nodes)
        self.assertLessEqual(len(item.message), 2000)
        self.assertIn("仅列出前", item.message)
        # 截短只少列中间节点，首尾闭合标记必须保留。
        self.assertIn(" → " + nodes[0], item.message)

    def test_oversized_cycle_is_rejected_explicitly(self):
        nodes = [f"N{index}" for index in range(MAX_ISSUE_REFS + 1)]
        with self.assertRaises(OrchestrationLimitError) as context:
            cycle_issue([*nodes, nodes[0]])
        self.assertEqual(context.exception.limit, MAX_ISSUE_REFS)
        self.assertEqual(context.exception.actual, MAX_ISSUE_REFS + 1)

    def test_too_many_graph_issues_raise_limit_error(self):
        # 30 个任务 × 99 条缺失依赖 = 2970 条缺陷，超过单次分析上限。
        tasks = [
            task(f"T{index}", dependencies=tuple(f"Z{n:03d}" for n in range(99)))
            for index in range(30)
        ]
        with self.assertRaises(OrchestrationLimitError):
            graph_issues(tasks)


class PlanDiffTest(unittest.TestCase):
    def test_detects_task_and_edge_changes(self):
        base = [timed("A", 2), timed("B", 2, dependencies=("A",)), timed("C", 1, dependencies=("B",))]
        target = [
            timed("A", 2),
            timed("B", 4, dependencies=("A",), name="改过的任务"),
            timed("D", 1, dependencies=("A",)),
        ]
        diff = diff_plans(base, target)
        self.assertEqual(diff.added_task_ids, ["D"])
        self.assertEqual(diff.removed_task_ids, ["C"])
        self.assertEqual(diff.modified_task_ids, ["B"])
        kinds = {delta.task_id: delta.kind for delta in diff.task_deltas}
        self.assertIs(kinds["D"], TaskChangeKind.ADDED)
        self.assertIs(kinds["C"], TaskChangeKind.REMOVED)
        self.assertIn("estimated_effort", {field for delta in diff.task_deltas if delta.task_id == "B" for field in delta.changed_fields})
        self.assertEqual(len(diff.edge_delta.removed), 1)
        self.assertEqual(diff.duration_before_hours, 5.0)
        self.assertEqual(diff.duration_after_hours, 6.0)

    def test_identical_plans_produce_empty_diff(self):
        tasks = [timed("A", 2), timed("B", 2, dependencies=("A",))]
        diff = diff_plans(tasks, tasks)
        self.assertEqual(diff.task_deltas, [])
        self.assertEqual(diff.edge_delta.added, [])
        self.assertEqual(diff.edge_delta.removed, [])
        self.assertIn("完全一致", diff.summary)
        self.assertTrue(diff.base_valid and diff.target_valid)

    def test_cyclic_version_has_no_duration_instead_of_zero(self):
        base = [timed("A", 2), timed("B", 2, dependencies=("A",))]
        target = [
            timed("A", 2, dependencies=("B",)),
            timed("B", 2, dependencies=("A",)),
        ]
        diff = diff_plans(base, target)

        self.assertTrue(diff.base_valid)
        self.assertFalse(diff.target_valid)
        self.assertEqual(diff.duration_before_hours, 4.0)
        self.assertIsNone(diff.duration_after_hours)
        self.assertIn("目标版本存在循环依赖", diff.summary)


if __name__ == "__main__":
    unittest.main()
