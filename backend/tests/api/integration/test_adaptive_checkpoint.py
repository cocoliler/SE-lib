"""Checkpoint, permission and replay coverage through the production planning entry points."""

import json
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from api_support import create_project, create_spec, default_proposals
from app.main import create_app
from app.providers import default
from flowstudio_pm.providers.deepseek import DeepSeekProvider
from flowstudio_pm.stages import OutlineTask


class _Interrupted(BaseException):
    pass


def test_real_checkpoint_resume_reuses_outline_and_charges_interrupted_attempt(settings, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-integration-key")
    settings = settings.with_overrides(default_model="deepseek-flash", model_allowlist=("deepseek-flash",))
    calls = []
    tasks = default_proposals()["diamond"]["tasks"]
    outline = [
        {key: task[key] for key in OutlineTask.model_fields if key in task}
        | {"module_id": "booking", "summary": task["description"]}
        for task in tasks
    ]

    def complete(request):
        material = json.loads(json.loads(request.content)["messages"][1]["content"])
        stage = material["stage"]
        calls.append(stage)
        if stage == "outline":
            answer = {"tasks": outline, "blocking_questions": []}
        elif len(calls) == 2:
            raise _Interrupted()
        else:
            assert stage == "review"
            answer = {"issues": []}
        return httpx.Response(200, json={
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(answer)}}],
            "usage": {"prompt_tokens": 45, "completion_tokens": 20, "total_tokens": 65},
        })

    monkeypatch.setattr(default, "DeepSeekProvider", lambda **kwargs: DeepSeekProvider(
        **kwargs, transport=httpx.MockTransport(complete),
    ))
    with TestClient(create_app(settings)) as client:
        project = create_project(client)
        spec = create_spec(client, project["id"])
        app = client.app
        # 将 worker 的领取与创建请求分开，模拟运行进程在第二次请求中退出。
        monkeypatch.setattr(app.state.queue, "submit", lambda _run_id: None)
        payload = {
            "spec_revision_id": spec["id"], "mode": "REAL",
            "config": {
                "model": "configured-default", "granularity": "standard", "planning_constraints": [],
                "strategy": "staged", "roles": {"reviewer": {"model": "configured-default"}},
            },
        }
        created = client.post("/api/v1/planning-runs", json=payload)
        assert created.status_code == 202, created.text
        run_id = created.json()["id"]
        with pytest.raises(_Interrupted):
            app.state.coordinator.process(run_id)
        checkpoint = client.get(f"/api/v1/planning-runs/{run_id}").json()
        assert checkpoint["progress"]["stage"] == "review"
        assert checkpoint["progress"]["completed_stages"] == ["outline"]
        assert checkpoint["progress"]["attempt_count"] == 2
        assert checkpoint["config_snapshot"]["roles"]["reviewer"]["model"] == "deepseek-flash"

    with TestClient(create_app(settings)) as client:
        path = f"/api/v1/planning-runs/{run_id}"
        assert client.get(path).json()["error"]["code"] == "PROCESS_INTERRUPTED"
        assert client.get(f"{path}/tasks").status_code == 409
        headers = {"Idempotency-Key": str(uuid4())}
        resumed = client.post(f"{path}/resume", headers=headers)
        assert resumed.status_code == 202, resumed.text
        assert client.post(f"{path}/resume", headers=headers).json() == resumed.json()
        run = client.get(path).json()
        assert run["status"] == "SUCCEEDED", run
        assert run["attempt_count"] == 3
        assert run["progress"]["accounted_tokens"] == checkpoint["progress"]["accounted_tokens"] + 65
        assert run["usage"]["total_tokens"] is None
        assert calls == ["outline", "review", "review"]
        assert client.get(f"{path}/tasks").status_code == 200


def test_role_model_must_resolve_through_allowlist(client):
    project = create_project(client)
    spec = create_spec(client, project["id"])
    response = client.post("/api/v1/planning-runs", json={
        "spec_revision_id": spec["id"], "mode": "REAL",
        "config": {
            "model": "configured-default", "granularity": "standard", "planning_constraints": [],
            "roles": {"refiner": {"model": "outside-allowlist"}},
        },
    })
    assert response.status_code == 422, response.text


def test_simultaneous_same_command_creates_a_single_queued_run(client, monkeypatch):
    project = create_project(client)
    spec = create_spec(client, project["id"])
    path = "/api/v1/planning-runs"
    body = {
        "spec_revision_id": spec["id"], "mode": "TEST", "fixture_id": "diamond",
        "config": {"model": "configured-default", "granularity": "standard", "planning_constraints": []},
    }
    submitted = []
    monkeypatch.setattr(client.app.state.queue, "submit", submitted.append)
    headers = {"Idempotency-Key": str(uuid4())}
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = [pool.submit(client.post, path, json=body, headers=headers) for _ in range(2)]
        first, second = [future.result() for future in pending]
    assert first.status_code == second.status_code == 202
    assert first.json() == second.json()
    assert submitted == [first.json()["id"]]
