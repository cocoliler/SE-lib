"""P1 模块/任务细化：只展开目标、锁定保留、服务端合并与全局校验。"""

from __future__ import annotations

from api_support import (
    create_plan,
    create_project,
    create_spec,
    input_task,
    make_planning_run,
    multi_outline,
    spec_content,
    task,
)
from flowstudio_contracts import (
    ModuleOutlinePayload,
    PlanningScope,
    TaskProposal,
)
from app.application.module_merge import merge_refinement

FIXTURE = "refine"
CONFIG = {
    "model": "configured-default",
    "granularity": "standard",
    "planning_constraints": [],
}


def _setup(client) -> tuple[dict, dict]:
    project = create_project(client)
    spec = create_spec(client, project["id"], spec_content())
    return project, spec


def _outline(client, spec_revision_id: str) -> dict:
    created = make_planning_run(client, spec_revision_id, fixture=FIXTURE, scope="OUTLINE")
    run = client.get(f"/api/v1/planning-runs/{created['id']}").json()
    assert run["status"] == "SUCCEEDED", run
    return run


def _refine_body(run: dict, spec_revision_id: str, **overrides) -> dict:
    body = {
        "spec_revision_id": spec_revision_id,
        "mode": "TEST",
        "scope": "MODULE_REFINE",
        "config": CONFIG,
        "fixture_id": FIXTURE,
        "base_modules": run["modules"],
        "base_tasks": run["proposal"]["tasks"],
    }
    body.update(overrides)
    return body


def _follow(client, created: dict) -> dict:
    assert created.status_code == 202, created.text
    return client.get(f"/api/v1/planning-runs/{created.json()['id']}").json()


def test_module_refine_replaces_only_target_and_repoints_cross_module_edges(client) -> None:
    project, spec = _setup(client)
    outline = _outline(client, spec["id"])
    base = {item["task_id"]: item for item in outline["proposal"]["tasks"]}

    run = _follow(
        client,
        client.post(
            "/api/v1/planning-runs",
            json=_refine_body(outline, spec["id"], module_id="M-BOOK"),
        ),
    )

    assert run["status"] == "SUCCEEDED", run
    assert run["scope"] == "MODULE_REFINE"
    assert run["module_id"] == "M-BOOK"
    assert run["refine"]["module_id"] == "M-BOOK"
    assert run["refine"]["task_id"] is None
    assert len(run["refine"]["base_hash"]) == 64
    assert set(run["refine"]["diff"]["added_task_ids"]) == {
        "R-M-BOOK-1",
        "R-M-BOOK-2",
        "R-M-BOOK-3",
    }
    assert run["refine"]["diff"]["removed_task_ids"] == ["T-BOOK"]
    assert run["validation_report"]["valid"] is True

    merged = {item["task_id"]: item for item in run["proposal"]["tasks"]}
    assert "T-BOOK" not in merged
    # 未涉及的模块任务逐字保留。
    assert merged["T-DATA"] == base["T-DATA"]
    # 下游按输入交付物重新指向新生产者，而不是指向被替换的粗任务。
    assert merged["T-NOTIFY"]["dependencies"] == ["R-M-BOOK-1"]
    assert merged["T-NOTIFY"]["inputs"][0]["task_id"] == "R-M-BOOK-1"

    modules = {item["module_id"]: item for item in run["modules"]}
    assert modules["M-BOOK"]["status"] == "refined"
    assert modules["M-DATA"]["status"] == "draft"
    assert modules["M-NOTIFY"]["status"] == "draft"

    saved = create_plan(
        client,
        project["id"],
        spec["id"],
        run["proposal"]["tasks"],
        planning_run_id=run["id"],
        modules=run["modules"],
    )
    assert saved.status_code == 201, saved.text
    assert saved.json()["revision"]["validation_report"]["valid"] is True


def test_task_refine_reuses_merge_without_touching_modules(client) -> None:
    _, spec = _setup(client)
    outline = _outline(client, spec["id"])

    run = _follow(
        client,
        client.post(
            "/api/v1/planning-runs",
            json=_refine_body(
                outline,
                spec["id"],
                scope="TASK_REFINE",
                module_id=None,
                task_id="T-BOOK",
            ),
        ),
    )

    assert run["status"] == "SUCCEEDED", run
    assert run["refine"]["scope"] == "TASK_REFINE"
    assert run["refine"]["task_id"] == "T-BOOK"
    assert set(run["refine"]["diff"]["added_task_ids"]) == {
        "R-T-BOOK-1",
        "R-T-BOOK-2",
        "R-T-BOOK-3",
    }
    assert run["refine"]["diff"]["removed_task_ids"] == ["T-BOOK"]
    assert all(item["status"] == "draft" for item in run["modules"])
    assert all(item["module_id"] == "M-BOOK" for item in run["proposal"]["tasks"] if item["task_id"].startswith("R-"))


def test_locked_task_is_preserved_during_refine(client) -> None:
    _, spec = _setup(client)
    outline = _outline(client, spec["id"])

    run = _follow(
        client,
        client.post(
            "/api/v1/planning-runs",
            json=_refine_body(
                outline,
                spec["id"],
                module_id="M-BOOK",
                locked_task_ids=["T-BOOK"],
            ),
        ),
    )

    assert run["status"] == "SUCCEEDED", run
    assert run["refine"]["diff"]["removed_task_ids"] == []
    merged = {item["task_id"]: item for item in run["proposal"]["tasks"]}
    assert merged["T-BOOK"] == next(
        item for item in outline["proposal"]["tasks"] if item["task_id"] == "T-BOOK"
    )
    assert "R-M-BOOK-1" in merged


def test_refine_request_rejects_missing_or_inconsistent_base(client) -> None:
    _, spec = _setup(client)
    outline = _outline(client, spec["id"])

    missing_base = client.post(
        "/api/v1/planning-runs",
        json={
            "spec_revision_id": spec["id"],
            "mode": "TEST",
            "scope": "MODULE_REFINE",
            "config": CONFIG,
            "fixture_id": FIXTURE,
            "module_id": "M-BOOK",
        },
    )
    assert missing_base.status_code == 422

    full_with_target = client.post(
        "/api/v1/planning-runs",
        json={
            "spec_revision_id": spec["id"],
            "mode": "TEST",
            "scope": "FULL",
            "config": CONFIG,
            "fixture_id": "diamond",
            "module_id": "M-BOOK",
        },
    )
    assert full_with_target.status_code == 422

    unknown_module = client.post(
        "/api/v1/planning-runs",
        json=_refine_body(outline, spec["id"], module_id="M-MISSING"),
    )
    assert unknown_module.status_code == 422

    unknown_lock = client.post(
        "/api/v1/planning-runs",
        json=_refine_body(outline, spec["id"], module_id="M-BOOK", locked_task_ids=["T-MISSING"]),
    )
    assert unknown_lock.status_code == 422

    locked_target = client.post(
        "/api/v1/planning-runs",
        json=_refine_body(
            outline,
            spec["id"],
            scope="TASK_REFINE",
            module_id=None,
            task_id="T-BOOK",
            locked_task_ids=["T-BOOK"],
        ),
    )
    assert locked_target.status_code == 422


def _merge_parts() -> tuple[list, list]:
    payload = ModuleOutlinePayload.model_validate(multi_outline())
    return list(payload.modules), list(payload.tasks)


def test_merge_rejects_partial_outputs_and_unknown_dependencies() -> None:
    modules, tasks = _merge_parts()
    partial = TaskProposal.model_validate(
        {
            "schema_version": "1.0",
            "tasks": [
                task(
                    "R-ONE",
                    deps=("T-DATA",),
                    module_id="M-BOOK",
                    deliverable=("booking_flow",),
                )
            ],
            "blocking_questions": [],
        }
    ).tasks
    outcome = merge_refinement(
        scope=PlanningScope.MODULE_REFINE,
        modules=modules,
        tasks=tasks,
        refined=partial,
        module_id="M-BOOK",
    )
    assert not outcome.valid
    assert any("产出没有对应交付物" in problem for problem in outcome.problems)

    unknown_dependency = TaskProposal.model_validate(
        {
            "schema_version": "1.0",
            "tasks": [
                task(
                    "R-ONE",
                    deps=("T-MISSING",),
                    module_id="M-BOOK",
                    deliverable=("booking_flow", "booking_calendar", "booking_cancel"),
                )
            ],
            "blocking_questions": [],
        }
    ).tasks
    outcome = merge_refinement(
        scope=PlanningScope.MODULE_REFINE,
        modules=modules,
        tasks=tasks,
        refined=unknown_dependency,
        module_id="M-BOOK",
    )
    assert not outcome.valid
    assert any("依赖不存在的任务 T-MISSING" in problem for problem in outcome.problems)


def test_merge_rejects_duplicate_and_locked_output_ids() -> None:
    modules, tasks = _merge_parts()
    duplicated = TaskProposal.model_validate(
        {
            "schema_version": "1.0",
            "tasks": [
                task(
                    "R-ONE",
                    module_id="M-BOOK",
                    deliverable=("booking_flow", "booking_calendar", "booking_cancel"),
                ),
                task(
                    "R-ONE",
                    module_id="M-BOOK",
                    deliverable=("booking_flow",),
                ),
            ],
            "blocking_questions": [],
        }
    )
    # 契约本身允许重复 task_id，合并层必须拒绝。
    outcome = merge_refinement(
        scope=PlanningScope.MODULE_REFINE,
        modules=modules,
        tasks=tasks,
        refined=duplicated.tasks,
        module_id="M-BOOK",
    )
    assert not outcome.valid
    assert any("任务 id 重复" in problem for problem in outcome.problems)

    locked_collision = TaskProposal.model_validate(
        {
            "schema_version": "1.0",
            "tasks": [
                task(
                    "T-BOOK",
                    module_id="M-BOOK",
                    deliverable=("booking_flow", "booking_calendar", "booking_cancel"),
                )
            ],
            "blocking_questions": [],
        }
    ).tasks
    outcome = merge_refinement(
        scope=PlanningScope.MODULE_REFINE,
        modules=modules,
        tasks=tasks,
        refined=locked_collision,
        module_id="M-BOOK",
        locked_task_ids=["T-BOOK"],
    )
    assert not outcome.valid
    assert any("锁定任务" in problem for problem in outcome.problems)

def test_merge_drops_reference_to_replaced_coarse_task() -> None:
    modules, tasks = _merge_parts()
    book = next(item for item in multi_outline()["tasks"] if item["task_id"] == "T-BOOK")
    candidate = task("R-ONE", deps=("T-BOOK",), module_id="M-BOOK")
    candidate["deliverables"] = [dict(item) for item in book["deliverables"]]
    refined = TaskProposal.model_validate(
        {"schema_version": "1.0", "tasks": [candidate], "blocking_questions": []}
    ).tasks
    outcome = merge_refinement(
        scope=PlanningScope.MODULE_REFINE,
        modules=modules,
        tasks=tasks,
        refined=refined,
        module_id="M-BOOK",
    )
    assert outcome.valid, outcome.problems
    merged = {item.task_id: item for item in outcome.tasks}
    assert merged["R-ONE"].dependencies == []
