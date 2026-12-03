"""C6.2 规则回归：新增分析层不得与既有编排器产生两套图语义。

重点是"同一输入、同一结论"，而不是重复测一遍 rules.py：
- 边集合必须与 build_plan 完全一致；
- 关键路径必须尊重拓扑批次，不能出现同一批内的先后关系；
- 有环时两个入口都要拒绝，不能一个报错一个给数。
"""

from __future__ import annotations

import unittest

import support  # noqa: F401  (路径引导必须先导入)
from flowstudio_contracts import IssueCode
from flowstudio_orchestration import (
    build_plan,
    compute_schedule,
    find_redundant_dependencies,
    graph_issues,
    scan_dependencies,
)
from support import spec, task


def diamond():
    return [
        task("A", requirements=("R1",)),
        task("B", dependencies=("A",), requirements=()),
        task("C", dependencies=("A",), requirements=()),
        task("D", dependencies=("B", "C"), requirements=()),
    ]


class GraphConsistencyTest(unittest.TestCase):
    def test_analysis_edges_match_orchestrator(self):
        tasks = diamond()
        derivation = build_plan(tasks, spec("R1"), None)
        self.assertTrue(derivation.validation_report.valid)

        derived = {(edge.source, edge.target) for edge in derivation.edges}
        scanned = {(edge.source, edge.target) for edge in scan_dependencies(tasks).edges}
        self.assertEqual(derived, scanned)

    def test_critical_path_respects_parallel_batches(self):
        tasks = diamond()
        derivation = build_plan(tasks, spec("R1"), None)
        schedule = compute_schedule(tasks)

        batch_of = {
            task_id: index
            for index, batch in enumerate(derivation.parallel_batches)
            for task_id in batch
        }
        for left, right in zip(schedule.critical_path, schedule.critical_path[1:]):
            self.assertLess(batch_of[left], batch_of[right])

    def test_cycle_is_rejected_by_both_entries(self):
        tasks = [
            task("A", dependencies=("B",), requirements=("R1",)),
            task("B", dependencies=("A",), requirements=()),
        ]
        derivation = build_plan(tasks, spec("R1"), None)
        self.assertFalse(derivation.validation_report.valid)
        self.assertIn(IssueCode.CYCLE, {item.code for item in derivation.validation_report.errors})

        schedule = compute_schedule(tasks)
        self.assertFalse(schedule.valid)
        self.assertEqual(schedule.schedules, [])

    def test_redundancy_scan_does_not_mutate_input(self):
        tasks = [
            task("A", requirements=("R1",)),
            task("B", dependencies=("A",), requirements=()),
            task("C", dependencies=("A", "B"), requirements=()),
        ]
        before = scan_dependencies(tasks).edges
        find_redundant_dependencies(tasks)
        after = scan_dependencies(tasks).edges
        self.assertEqual(before, after)

    def test_analysis_cycle_issue_matches_orchestrator(self):
        # 环 A→B→C→A，D 是环的下游。两个入口的 CYCLE 缺陷必须逐字段一致，
        # 且都不能把 D 算成环上节点。
        tasks = [
            task("A", dependencies=("C",), requirements=("R1",)),
            task("B", dependencies=("A",)),
            task("C", dependencies=("B",)),
            task("D", dependencies=("C",)),
        ]
        derivation = build_plan(tasks, spec("R1"), None)
        engine_cycle = next(
            item for item in derivation.validation_report.errors if item.code is IssueCode.CYCLE
        )
        analysis_cycles = [item for item in graph_issues(tasks) if item.code is IssueCode.CYCLE]

        self.assertEqual(len(analysis_cycles), 1)
        self.assertEqual(
            analysis_cycles[0].model_dump(mode="json"),
            engine_cycle.model_dump(mode="json"),
        )
        self.assertEqual(sorted(analysis_cycles[0].task_ids), ["A", "B", "C"])

    def test_missing_dependency_stays_out_of_schedule(self):
        tasks = [
            task("A", requirements=("R1",)),
            task("B", dependencies=("Z",), requirements=()),
        ]
        derivation = build_plan(tasks, spec("R1"), None)
        self.assertFalse(derivation.validation_report.valid)
        self.assertIn(
            IssueCode.MISSING_DEPENDENCY,
            {item.code for item in derivation.validation_report.errors},
        )

        schedule = compute_schedule(tasks)
        edge_pairs = {(edge.source, edge.target) for edge in scan_dependencies(tasks).edges}
        self.assertNotIn(("Z", "B"), edge_pairs)
        self.assertTrue(schedule.valid)


if __name__ == "__main__":
    unittest.main()
