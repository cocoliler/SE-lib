"""C3 增量变更验收：规格差异、影响范围、下游传播与增量合并。"""

from __future__ import annotations

import support  # noqa: F401  先完成路径引导

import unittest

from flowstudio_contracts import ChangeType, ImpactReason
from flowstudio_orchestration import analyze_impact, diff_specs, merge_tasks
from support import requirement, spec, task


BASE_ID = "00000000-0000-4000-8000-000000000001"
TARGET_ID = "00000000-0000-4000-8000-000000000002"


def diff(base, target):
    return diff_specs(base, target, base_revision_id=BASE_ID, target_revision_id=TARGET_ID)


class DiffSpecTest(unittest.TestCase):
    def test_identical_specs_report_no_change(self) -> None:
        content = spec("R-01", "R-02")
        result = diff(content, content)

        self.assertEqual(result.added_requirement_ids, [])
        self.assertEqual(result.removed_requirement_ids, [])
        self.assertEqual(result.modified_requirement_ids, [])
        self.assertEqual(result.unchanged_requirement_ids, ["R-01", "R-02"])
        self.assertEqual(result.product_fields, [])
        self.assertEqual(str(result.base_revision_id), BASE_ID)
        self.assertEqual(str(result.target_revision_id), TARGET_ID)

    def test_added_and_removed_requirements(self) -> None:
        base = spec("R-01", "R-02")
        target = spec("R-01", "R-03")
        result = diff(base, target)

        self.assertEqual(result.added_requirement_ids, ["R-03"])
        self.assertEqual(result.removed_requirement_ids, ["R-02"])
        self.assertEqual(result.unchanged_requirement_ids, ["R-01"])
        changes = {item.requirement_id: item.change_type for item in result.requirement_changes}
        self.assertIs(changes["R-03"], ChangeType.ADDED)
        self.assertIs(changes["R-02"], ChangeType.REMOVED)

    def test_modified_requirement_keeps_id_and_lists_fields(self) -> None:
        base = spec("R-01")
        changed = requirement("R-01").model_copy(
            update={"text": "变更后的需求正文", "priority": requirement("R-01").priority}
        )
        target = spec(changed)
        result = diff(base, target)

        self.assertEqual(result.modified_requirement_ids, ["R-01"])
        change = result.requirement_changes[0]
        self.assertIs(change.change_type, ChangeType.MODIFIED)
        self.assertIn("text", change.changed_fields)

    def test_product_field_change_is_reported(self) -> None:
        base = spec("R-01")
        target = base.model_copy(update={"goals": ["变更后的目标"]})
        result = diff(base, target)

        self.assertEqual(result.product_fields, ["goals"])
        self.assertEqual(result.unchanged_requirement_ids, ["R-01"])


class ImpactTest(unittest.TestCase):
    def test_modified_requirement_marks_direct_and_downstream(self) -> None:
        base = spec("R-01", "R-02")
        target = spec(requirement("R-01").model_copy(update={"text": "需求改了"}), "R-02")
        tasks = [
            task("A", requirements=("R-01",)),
            task("B", dependencies=("A",)),
            task("C", dependencies=("B",)),
            task("D", requirements=("R-02",)),
        ]

        impact = analyze_impact(diff(base, target), tasks)

        self.assertEqual(impact.direct_task_ids, ["A"])
        self.assertEqual(impact.downstream_task_ids, ["B", "C"])
        self.assertEqual(impact.unaffected_task_ids, ["D"])
        reasons = {item.task_id: item.reason for item in impact.impacted_tasks}
        self.assertIs(reasons["A"], ImpactReason.MODIFIED_REQUIREMENT)
        self.assertIs(reasons["B"], ImpactReason.DOWNSTREAM)
        via = {item.task_id: item.via_task_id for item in impact.impacted_tasks}
        self.assertEqual(via["B"], "A")
        self.assertEqual(via["C"], "B")

    def test_removed_requirement_reports_orphan_task(self) -> None:
        base = spec("R-01", "R-02")
        target = spec("R-01")
        tasks = [task("A", requirements=("R-01",)), task("B", requirements=("R-02",))]

        impact = analyze_impact(diff(base, target), tasks)

        self.assertEqual(impact.direct_task_ids, ["B"])
        self.assertEqual(impact.orphan_task_ids, ["B"])
        self.assertEqual(
            impact.impacted_tasks[0].reason, ImpactReason.REMOVED_REQUIREMENT
        )

    def test_added_requirement_without_task_is_uncovered(self) -> None:
        base = spec("R-01")
        target = spec("R-01", "R-99")
        tasks = [task("A", requirements=("R-01",))]

        impact = analyze_impact(diff(base, target), tasks)

        self.assertEqual(impact.uncovered_added_requirement_ids, ["R-99"])
        self.assertEqual(impact.direct_task_ids, [])
        self.assertEqual(impact.unaffected_task_ids, ["A"])


class MergeTaskTest(unittest.TestCase):
    def test_replace_add_remove_keeps_other_tasks(self) -> None:
        base = [task("A"), task("B"), task("C")]
        replacement = task("B", name="重写后的 B")
        fresh = task("X")

        merged = merge_tasks(base, upserts=[replacement, fresh], remove_task_ids=["C"])

        ids = [item.task_id for item in merged]
        self.assertEqual(ids, ["A", "B", "X"])
        self.assertEqual(merged[1].name, "重写后的 B")

    def test_empty_patch_returns_original_order(self) -> None:
        base = [task("A"), task("B")]
        self.assertEqual([item.task_id for item in merge_tasks(base)], ["A", "B"])


if __name__ == "__main__":
    unittest.main()
