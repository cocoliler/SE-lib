"""C6.1 规模测试：百级与千级任务图上的分析耗时。

计时不含任务对象构造：构造是 pydantic 校验成本，与算法无关，
混在一起会让"图算法变慢"这类回归被噪声掩盖。
阈值刻意放宽到 3 秒，只拦"复杂度爆炸"，不拦机器差异。
"""

from __future__ import annotations

import time
import unittest

import support  # noqa: F401  (路径引导必须先导入)
from flowstudio_contracts import ExecutabilityRiskKind, Task
from flowstudio_orchestration import (
    assess_executability,
    compute_schedule,
    find_redundant_dependencies,
    graph_issues,
)
from support import task

BUDGET_SECONDS = 3.0


def layered_graph(count: int, width: int) -> list[Task]:
    """构造分层 DAG：层内并行，每个任务依赖上一层相邻任务。

    行尾任务回绕到本层最后一个，避免跨层引用把自己变成下一层的前驱——
    那会让"层"失去意义，关键路径深度不再等于层数。
    """
    tasks: list[Task] = []
    for index in range(count):
        layer = index // width
        offset = index % width
        dependencies: tuple[str, ...] = ()
        if layer > 0:
            base = (layer - 1) * width
            neighbour = offset + 1 if offset + 1 < width else offset
            dependencies = tuple(dict.fromkeys((f"T{base + offset}", f"T{base + neighbour}")))
        tasks.append(task(f"T{index}", dependencies=dependencies))
    return tasks


def closure_layers(count: int, width: int) -> list[Task]:
    """每个任务依赖前面所有层的全部任务：跨层边全是冗余边的最坏情况。"""
    tasks: list[Task] = []
    for index in range(count):
        dependencies = tuple(f"T{n}" for n in range((index // width) * width))
        tasks.append(task(f"T{index}", dependencies=dependencies))
    return tasks


class ScaleTest(unittest.TestCase):
    def test_hundred_task_graph_stays_within_budget(self):
        tasks = layered_graph(100, width=10)
        started = time.perf_counter()
        report = compute_schedule(tasks)
        redundancy = find_redundant_dependencies(tasks)
        risks = assess_executability(tasks, report)
        elapsed = time.perf_counter() - started

        self.assertTrue(report.valid)
        self.assertGreater(report.project_duration_hours, 0.0)
        self.assertIsNotNone(redundancy.optimized_edge_count)
        self.assertIsNotNone(risks.feasible)
        self.assertLess(elapsed, BUDGET_SECONDS, f"百级任务分析耗时 {elapsed:.3f}s")

    def test_thousand_task_graph_stays_within_budget(self):
        tasks = layered_graph(1000, width=25)
        started = time.perf_counter()
        report = compute_schedule(tasks)
        elapsed = time.perf_counter() - started

        self.assertTrue(report.valid)
        self.assertEqual(len(report.schedules), 1000)
        self.assertGreater(report.project_duration_hours, 0.0)
        self.assertLess(elapsed, BUDGET_SECONDS, f"千级任务关键路径耗时 {elapsed:.3f}s")

    def test_thousand_task_schedule_has_single_critical_chain(self):
        tasks = layered_graph(1000, width=25)
        report = compute_schedule(tasks)
        self.assertGreaterEqual(int(report.critical_path[-1][1:]), 975)
        self.assertEqual(len(report.critical_path), 40)
        self.assertLess(int(report.critical_path[0][1:]), 25)

    def test_thousand_task_full_pipeline_stays_within_budget(self):
        # 回归：此前千级任务下角色超载风险的 task_ids 越过契约上限，直接抛校验异常。
        tasks = layered_graph(1000, width=25)
        started = time.perf_counter()
        report = compute_schedule(tasks)
        find_redundant_dependencies(tasks)
        issues = graph_issues(tasks)
        risks = assess_executability(tasks, report, issues=issues)
        elapsed = time.perf_counter() - started

        self.assertFalse(risks.feasible)
        overload = next(risk for risk in risks.risks if risk.kind is ExecutabilityRiskKind.ROLE_OVERLOAD)
        self.assertEqual(len(overload.task_ids), 1000)
        self.assertLess(elapsed, BUDGET_SECONDS, f"千级任务全链路分析耗时 {elapsed:.3f}s")

    def test_dense_closure_graph_stays_within_budget(self):
        # 4500 条边、3600 条冗余：明细截断到 1000 条，但每条都要给出真实替代路径。
        tasks = closure_layers(100, width=10)
        started = time.perf_counter()
        report = find_redundant_dependencies(tasks)
        elapsed = time.perf_counter() - started

        self.assertEqual(report.redundant_edge_count, 3600)
        self.assertTrue(report.truncated)
        self.assertEqual(len(report.redundant_edges), 1000)
        self.assertLess(elapsed, BUDGET_SECONDS, f"密集图冗余检测耗时 {elapsed:.3f}s")


if __name__ == "__main__":
    unittest.main()
