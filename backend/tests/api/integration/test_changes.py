"""C3 变更分析接口：/spec-changes 的端到端行为。"""

from __future__ import annotations

from api_support import (
    create_project,
    create_spec,
    input_task,
    requirement,
    spec_content,
    task,
)


def _change(client, base_id: str, target_id: str, tasks: list[dict]):
    return client.post(
        "/api/v1/spec-changes",
        json={
            "base_revision_id": base_id,
            "target_revision_id": target_id,
            "tasks": tasks,
        },
    )


def test_spec_change_reports_diff_impact_and_preview(client) -> None:
    project = create_project(client)
    base = create_spec(
        client,
        project["id"],
        spec_content(requirements=[requirement("R1"), requirement("R2")]),
    )
    target = create_spec(
        client,
        project["id"],
        spec_content(
            requirements=[requirement("R1", text="修改后的需求正文"), requirement("R3")]
        ),
        expected=1,
    )

    tasks = [
        task("A", reqs=("R1",)),
        task("B", deps=("A",), inputs=(input_task("A"),), reqs=()),
        task("C", reqs=("R2",)),
    ]

    response = _change(client, base["id"], target["id"], tasks)
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["diff"]["modified_requirement_ids"] == ["R1"]
    assert body["diff"]["removed_requirement_ids"] == ["R2"]
    assert body["diff"]["added_requirement_ids"] == ["R3"]
    assert body["diff"]["unchanged_requirement_ids"] == []

    assert body["impact"]["direct_task_ids"] == ["A", "C"]
    assert body["impact"]["downstream_task_ids"] == ["B"]
    assert body["impact"]["unaffected_task_ids"] == []
    assert body["impact"]["uncovered_added_requirement_ids"] == ["R3"]
    assert body["impact"]["orphan_task_ids"] == ["C"]

    reasons = {item["task_id"]: item["reason"] for item in body["impact"]["impacted_tasks"]}
    assert reasons["A"] == "modified_requirement"
    assert reasons["C"] == "removed_requirement"
    assert reasons["B"] == "downstream"

    preview = body["preview"]["validation_report"]
    assert preview["valid"] is False
    codes = {item["code"] for item in preview["errors"]}
    # 结构规则先于覆盖规则执行：引用已删除需求会先报 UNKNOWN_REQUIREMENT，
    # 覆盖检查不再继续，这正是编排器"先结构、后覆盖"的既定顺序。
    assert "UNKNOWN_REQUIREMENT" in codes


def test_spec_change_without_semantic_change_is_valid_preview(client) -> None:
    project = create_project(client)
    content = spec_content(requirements=[requirement("R1")])
    base = create_spec(client, project["id"], content)
    target = create_spec(client, project["id"], content, expected=1)

    response = _change(client, base["id"], target["id"], [task("A", reqs=("R1",))])
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["diff"]["requirement_changes"] == []
    assert body["impact"]["impacted_tasks"] == []
    assert body["impact"]["unaffected_task_ids"] == ["A"]
    assert body["preview"]["validation_report"]["valid"] is True


def test_spec_change_rejects_cross_project_versions(client) -> None:
    first = create_project(client, "项目甲")
    second = create_project(client, "项目乙")
    left = create_spec(client, first["id"])
    right = create_spec(client, second["id"])

    response = _change(client, left["id"], right["id"], [task("A")])
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "VALIDATION_FAILED"


def test_spec_change_unknown_revision_returns_404(client) -> None:
    missing = "00000000-0000-4000-8000-000000000000"
    response = _change(client, missing, missing, [task("A")])
    assert response.status_code == 404, response.text
