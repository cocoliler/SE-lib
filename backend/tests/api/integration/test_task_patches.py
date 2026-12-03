"""局部细化须使用同一条冻结规格与计划，应用时由服务端校验作用域。"""

import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from time import sleep
from uuid import uuid4

import httpx
from api_support import create_plan, create_project, create_spec, diamond_tasks, input_task, task
from app.application import task_patch_service
from flowstudio_pm.providers.deepseek import DeepSeekProvider


def _plan(client):
    project = create_project(client)
    spec = create_spec(client, project["id"])
    response = create_plan(client, project["id"], spec["id"], diamond_tasks())
    assert response.status_code == 201, response.text
    return response.json()["revision"]


def _preview(client, revision, target="B", mode="TEST", headers=None):
    return client.post(f"/api/v1/plan-revisions/{revision['id']}/task-patch-previews", json={
        "base_hash": revision["hash"],
        "target_task_id": target,
        "instructions": "补充验证依据",
        "mode": mode,
    }, headers=headers)


def _apply(client, revision, patch, headers=None):
    return client.post(f"/api/v1/plan-revisions/{revision['id']}/task-patch-applications", json={
        "patch": patch, "confirmed_assumption_ids": [], "name": "局部细化计划",
    }, headers=headers)


def test_preview_then_apply_keeps_scope_and_replays_same_revision(client):
    base = _plan(client)
    response = _preview(client, base)
    assert response.status_code == 200, response.text
    preview = response.json()
    assert preview["validation_report"]["valid"]
    assert set(preview["affected_task_ids"]) == {"B", "D"}
    patch = preview["patch"]
    assert patch["base_hash"] == base["hash"]
    assert patch["base_plan_revision_id"] == base["id"]
    assert patch["spec_revision_id"] == base["spec_revision_id"]

    header = {"Idempotency-Key": str(uuid4())}
    saved = _apply(client, base, patch, header)
    assert saved.status_code == 201, saved.text
    version = saved.json()
    assert version["parent_revision_id"] == base["id"]
    assert version["revision"] == 2
    assert _apply(client, base, patch, header).json() == version
    assert _apply(client, base, patch).status_code == 409
    assert _preview(client, base).status_code == 409
    old_tasks = {item["task_id"]: item for item in base["tasks"]}
    new_tasks = {item["task_id"]: item for item in version["tasks"]}
    assert new_tasks["B"] != old_tasks["B"]
    assert all(new_tasks[key] == old_tasks[key] for key in ("A", "C", "D"))
    assert client.get(f"/api/v1/plan-revisions/{base['id']}").json() == base


def test_patch_rechecks_hash_scope_and_graph_before_any_save(client):
    base = _plan(client)
    preview = _preview(client, base)
    assert preview.status_code == 200, preview.text
    patch = preview.json()["patch"]
    bad_hash = {**patch, "base_hash": "0" * 64}
    assert _apply(client, base, bad_hash).status_code == 409

    out_of_scope = deepcopy(patch)
    out_of_scope["operations"][0]["task"]["task_id"] = "C"
    assert _apply(client, base, out_of_scope).status_code == 422

    removed_boundary = deepcopy(patch)
    removed_boundary["operations"][0]["task"]["deliverables"][0]["id"] = "different"
    response = _apply(client, base, removed_boundary)
    assert response.status_code == 422, response.text
    assert "MISSING_INPUT" in [item["code"] for item in response.json()["error"]["issues"]]

    cycle = deepcopy(patch)
    cycle["operations"].append({"op": "add", "task": task("B1", deps=("B",), inputs=(input_task("B"),))})
    cycle["operations"][0]["task"]["dependencies"].append("B1")
    response = _apply(client, base, cycle)
    assert response.status_code == 422, response.text
    assert "CYCLE" in [item["code"] for item in response.json()["error"]["issues"]]

    revisions = client.get(f"/api/v1/plans/{base['plan_id']}/revisions").json()["items"]
    assert [item["revision"] for item in revisions] == [1]


def test_patch_add_can_only_attach_tasks_within_refinement_scope(client):
    base = _plan(client)
    preview = _preview(client, base)
    assert preview.status_code == 200, preview.text
    patch = preview.json()["patch"]
    detached = deepcopy(patch)
    detached["operations"].append({"op": "add", "task": task("B1", deps=("C",))})
    assert _apply(client, base, detached).status_code == 422

    patch["operations"].append({"op": "add", "task": task("B1", deps=("B",), inputs=(input_task("B"),))})
    applied = _apply(client, base, patch)
    assert applied.status_code == 201, applied.text
    assert "B1" in applied.json()["ordered_task_ids"]


def test_real_patch_preview_calls_transport_once_for_concurrent_replayed_key(client, monkeypatch):
    project = create_project(client)
    spec = create_spec(client, project["id"])
    started = client.post("/api/v1/planning-runs", json={
        "spec_revision_id": spec["id"], "mode": "TEST", "fixture_id": "diamond",
        "config": {"model": "configured-default", "granularity": "standard", "planning_constraints": [],
                   "roles": {"refiner": {"capabilities": ["需求验收"], "instructions": "列出验收细节"}}},
    })
    assert started.status_code == 202, started.text
    saved = create_plan(client, project["id"], spec["id"], diamond_tasks(), planning_run_id=started.json()["id"])
    assert saved.status_code == 201, saved.text
    base = saved.json()["revision"]
    original = next(item for item in base["tasks"] if item["task_id"] == "B")
    calls = []

    def mock_reply(request):
        payload = json.loads(request.content)
        calls.append(payload)
        sleep(0.08)
        return httpx.Response(200, json={
            "id": "mock-patch-request",
            "usage": {"prompt_tokens": 960, "completion_tokens": 180, "total_tokens": 1140},
            "choices": [{"message": {"content": json.dumps({
                "schema_version": "1.0",
                "blocking_questions": [],
                "tasks": [{**original, "description": "明确测试成果范围"}],
            })}, "finish_reason": "stop"}],
        })

    monkeypatch.setenv("DEEPSEEK_API_KEY", "mock-key-for-local-provider")
    monkeypatch.setattr(task_patch_service, "DeepSeekProvider", lambda **kwargs: DeepSeekProvider(
        **kwargs, transport=httpx.MockTransport(mock_reply)
    ))
    headers = {"Idempotency-Key": str(uuid4())}
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(pool.map(lambda _: _preview(client, base, mode="REAL", headers=headers), range(2)))

    assert first.status_code == second.status_code == 200, (first.text, second.text)
    assert first.json() == second.json()
    assert len(calls) == 1
    assert calls[0]["max_tokens"] <= 3072
    context = json.loads(calls[0]["messages"][1]["content"])
    assert [requirement["id"] for requirement in context["requirements"]] == ["R1"]
    assert [entry["task_id"] for entry in context["upstream"]] == ["A"]
    assert [entry["task_id"] for entry in context["downstream"]] == ["D"]
    assert context["refiner_profile"] == {"capabilities": ["需求验收"], "instructions": "列出验收细节"}
    assert first.json()["usage"]["total_tokens"] == 1140
    applied = _apply(client, base, first.json()["patch"])
    assert applied.status_code == 201, applied.text
    assert applied.json()["origin_mode"] == "TEST"
