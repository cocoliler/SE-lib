"""C4/C5 分析接口：/plan-analyses、/plan-diffs、/stage-gates 的端到端行为。"""

from __future__ import annotations

from api_support import input_task, task


def _effort(hours: float) -> dict:
    return {"min_hours": hours, "max_hours": hours, "basis": "测试估算", "is_estimate": True}


def _timed(task_id: str, hours: float, **kwargs) -> dict:
    payload = task(task_id, **kwargs)
    payload["estimated_effort"] = _effort(hours)
    return payload


def test_plan_analysis_reports_critical_path_and_redundancy(client) -> None:
    tasks = [
        _timed("A", 2, reqs=("R1",)),
        _timed("B", 3, deps=("A",), inputs=(input_task("A"),), reqs=()),
        _timed("C", 1, deps=("A", "B"), inputs=(input_task("A"), input_task("B")), reqs=()),
    ]
    response = client.post("/api/v1/plan-analyses", json={"tasks": tasks})
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["critical_path"]["valid"] is True
    assert body["critical_path"]["critical_path"] == ["A", "B", "C"]
    assert body["critical_path"]["project_duration_hours"] == 6.0
    assert body["critical_path"]["assumed_duration_count"] == 0
    assert len(body["redundancy"]["redundant_edges"]) == 1
    assert body["redundancy"]["optimized_edge_count"] == 2
    assert body["executability"]["feasible"] is True
    assert body["executability"]["risks"] == []
    assert body["issues"] == []


def test_plan_analysis_reports_cycle_without_schedule(client) -> None:
    tasks = [
        _timed("A", 1, deps=("B",), reqs=()),
        _timed("B", 1, deps=("A",), reqs=()),
    ]
    body = client.post("/api/v1/plan-analyses", json={"tasks": tasks}).json()

    assert body["critical_path"]["valid"] is False
    assert body["critical_path"]["schedules"] == []
    assert [item["code"] for item in body["issues"]] == ["CYCLE"]
    # 与编排器的保存门槛同口径：有环就不能说"可执行"。
    assert body["executability"]["feasible"] is False
    assert [risk["kind"] for risk in body["executability"]["risks"]][0] == "INVALID_GRAPH"
    assert body["executability"]["risks"][0]["severity"] == "high"


def test_plan_analysis_handles_thousand_tasks_without_server_error(client) -> None:
    # 回归：角色超载风险的 task_ids 此前越过契约上限，接口返回 500。
    tasks = [
        _timed(f"T{index:03d}", 4, deps=(f"T{index - 1:03d}",) if index else (), reqs=())
        for index in range(1000)
    ]
    response = client.post("/api/v1/plan-analyses", json={"tasks": tasks})
    assert response.status_code == 200, response.text
    body = response.json()

    overload = next(risk for risk in body["executability"]["risks"] if risk["kind"] == "ROLE_OVERLOAD")
    assert len(overload["task_ids"]) == 1000


def test_plan_analysis_rejects_runaway_graph_with_422(client) -> None:
    # 30 个任务 × 99 条缺失依赖 = 2970 条缺陷，超出单次分析上限：应 422 而不是 500。
    tasks = [
        task(f"T{index:02d}", deps=tuple(f"Z{n:03d}" for n in range(99)), reqs=())
        for index in range(30)
    ]
    response = client.post("/api/v1/plan-analyses", json={"tasks": tasks})
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "VALIDATION_FAILED"


def test_plan_diff_marks_cyclic_version_as_incomparable(client) -> None:
    base = [_timed("A", 2, reqs=("R1",)), _timed("B", 2, deps=("A",), reqs=())]
    target = [_timed("A", 2, deps=("B",), reqs=("R1",)), _timed("B", 2, deps=("A",), reqs=())]
    body = client.post("/api/v1/plan-diffs", json={"base_tasks": base, "target_tasks": target}).json()

    assert body["base_valid"] is True
    assert body["target_valid"] is False
    assert body["duration_before_hours"] == 4.0
    assert body["duration_after_hours"] is None
    assert "目标版本存在循环依赖" in body["summary"]


def test_plan_analysis_flags_role_overload(client) -> None:
    tasks = [
        _timed(f"T{index}", 10, deps=(f"T{index - 1}",) if index else (), reqs=())
        for index in range(5)
    ]
    body = client.post("/api/v1/plan-analyses", json={"tasks": tasks}).json()

    kinds = {risk["kind"] for risk in body["executability"]["risks"]}
    assert "ROLE_OVERLOAD" in kinds
    overload = next(risk for risk in body["executability"]["risks"] if risk["kind"] == "ROLE_OVERLOAD")
    assert overload["severity"] == "medium"
    assert overload["task_ids"] == ["T0", "T1", "T2", "T3", "T4"]


def test_plan_diff_reports_duration_change(client) -> None:
    base = [
        _timed("A", 2, reqs=("R1",)),
        _timed("B", 2, deps=("A",), inputs=(input_task("A"),), reqs=()),
    ]
    target = [
        _timed("A", 2, reqs=("R1",)),
        _timed("B", 4, deps=("A",), inputs=(input_task("A"),), reqs=()),
    ]
    response = client.post(
        "/api/v1/plan-diffs",
        json={"base_tasks": base, "target_tasks": target, "base_label": "v1", "target_label": "v2"},
    )
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["base_label"] == "v1"
    assert body["target_label"] == "v2"
    assert body["modified_task_ids"] == ["B"]
    assert body["added_task_ids"] == []
    assert body["duration_before_hours"] == 4.0
    assert body["duration_after_hours"] == 6.0
    assert "修改 1 条任务" in body["summary"]


def test_stage_gates_track_progress(client) -> None:
    tasks = [
        task("D1", stage="design", reqs=("R1",)),
        task("B1", stage="build", category="build", role="engineer", reqs=()),
    ]
    body = {
        "tasks": tasks,
        "completed_task_ids": ["D1"],
        "policy": {
            "schema_version": "1.0",
            "rules_version": "1.0",
            "stage_order": ["design", "build"],
            "rules": [],
            "min_completion_ratio": 1.0,
        },
    }
    response = client.post("/api/v1/stage-gates", json=body)
    assert response.status_code == 200, response.text
    payload = response.json()

    assert payload["stages"][0]["state"] == "completed"
    assert payload["stages"][0]["completion_ratio"] == 1.0
    assert payload["stages"][1]["state"] == "not_started"
    assert payload["active_stage_id"] == "build"
    assert payload["all_stages_passed"] is False


def test_stage_gates_reject_unknown_stage(client) -> None:
    body = {
        "tasks": [task("X1", stage="unknown", reqs=("R1",))],
        "completed_task_ids": [],
        "policy": {
            "schema_version": "1.0",
            "rules_version": "1.0",
            "stage_order": ["design"],
            "rules": [],
            "min_completion_ratio": 1.0,
        },
    }
    payload = client.post("/api/v1/stage-gates", json=body).json()
    # 任务的阶段不在策略里；同时策略声明的 design 阶段没有任何任务，不能静默算通过。
    assert [item["code"] for item in payload["issues"]] == ["INVALID_STAGE", "POLICY_UNSATISFIABLE"]
    assert payload["all_stages_passed"] is False
