"""执行交接 API 验收（P5）：就绪门禁、幂等、未解析引用与独立历史。"""

from __future__ import annotations

from uuid import uuid4

from api_support import create_project
from test_workflows import draft_for


def builtin_definition(with_input: bool = False) -> dict:
    definition = {
        "workflow_id": str(uuid4()),
        "workflow_type": "software_development",
        "nodes": [
            {"node_id": "start", "type": "start", "name": "开始",
             "config": {}, "outputs": [{"port": "out"}]},
            {"node_id": "end", "type": "end", "name": "结束",
             "config": {}, "inputs": [{"port": "in", "fields": ["REQ"] if with_input else []}]},
        ],
        "edges": [{"source_node_id": "start", "source_port": "out",
                   "target_node_id": "end", "target_port": "in"}],
    }
    if with_input:
        definition["inputs"] = [{"id": "REQ", "name": "需求", "kind": "spec_revision"}]
        definition["data_bindings"] = [{
            "binding_id": "b1",
            "source": {"kind": "workflow_input", "input_id": "REQ"},
            "target": {"node_id": "end", "field": "REQ"},
        }]
    return definition


def frozen(client, *, with_input: bool = False):
    project = create_project(client, "交接项目")
    imported = client.post(
        f"/api/v1/projects/{project['id']}/workflows/import",
        json={"definition": builtin_definition(with_input=with_input)},
    )
    assert imported.status_code == 201, imported.text
    draft = imported.json()
    version = client.post(
        f"/api/v1/workflows/{draft['id']}/versions",
        json={"expected_revision": draft["revision"], "name": "交接版本"},
    )
    assert version.status_code == 201, version.text
    return version.json()


def request(version, inputs: dict | None = None) -> dict:
    return {"version_id": version["id"], "inputs": inputs or {}}


def test_capabilities_default_to_unavailable(client) -> None:
    response = client.get("/api/v1/execution-capabilities")
    assert response.status_code == 200
    body = response.json()
    assert body["available"] is False
    assert body["node_types"] == []
    assert body["source"] == "none"


def test_only_ready_version_can_be_handed_off(client) -> None:
    draft = draft_for(client)
    version = client.post(
        f"/api/v1/workflows/{draft['id']}/versions", json={"expected_revision": 1}
    ).json()
    assert version["validation_report"]["readiness"]["execution_ready"] is False
    response = client.post("/api/v1/executions", json=request(version))
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "VALIDATION_FAILED"
    assert [item["code"] for item in error["issues"]] == ["EXECUTION_NOT_READY"]
    history = client.get(f"/api/v1/workflow-versions/{version['id']}/executions")
    assert history.json()["items"] == []


def test_handoff_is_idempotent_and_does_not_change_frozen_version(client) -> None:
    version = frozen(client)
    before = client.get(f"/api/v1/workflow-versions/{version['id']}").json()
    first = client.post("/api/v1/executions", json=request(version))
    assert first.status_code == 201, first.text
    receipt = first.json()
    assert receipt["status"] == "ACCEPTED"
    assert receipt["run_id"]

    second = client.post("/api/v1/executions", json=request(version))
    assert second.status_code == 201
    assert second.json()["id"] == receipt["id"]
    assert second.json()["run_id"] == receipt["run_id"]

    after = client.get(f"/api/v1/workflow-versions/{version['id']}").json()
    assert after == before
    history = client.get(f"/api/v1/workflow-versions/{version['id']}/executions")
    assert history.status_code == 200
    assert [item["id"] for item in history.json()["items"]] == [receipt["id"]]


def test_unresolved_reference_is_explicit(client) -> None:
    version = frozen(client, with_input=True)
    missing = client.post("/api/v1/executions", json=request(version))
    assert missing.status_code == 422, missing.text
    assert missing.json()["error"]["code"] == "UNRESOLVED_REFERENCE", missing.text
    assert "REQ" in missing.json()["error"]["message"]

    accepted = client.post("/api/v1/executions", json=request(version, {"REQ": "规格内容"}))
    assert accepted.status_code == 201, accepted.text
    assert accepted.json()["status"] == "ACCEPTED"
