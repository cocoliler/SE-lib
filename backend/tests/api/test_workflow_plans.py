"""P2 计划草案预览：展开、配置派生、端口推断、跨项目与不落库。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from api_support import create_plan, create_project, create_spec, input_spec, input_task, requirement, spec_content, task


def plan_node(node_id: str, node_type: str, **overrides) -> dict:
    payload = {
        "node_id": node_id,
        "node_type": node_type,
        "name": node_id,
        "purpose": "",
        "task_refs": [],
        "requirement_refs": [],
        "config": None,
    }
    payload.update(overrides)
    return payload


def draft(nodes: list[dict], edges: list[dict], **overrides) -> dict:
    payload = {
        "title": "草案",
        "rationale": "",
        "inputs": [],
        "nodes": nodes,
        "edges": edges,
        "data_bindings": [],
        "declared_outputs": {},
    }
    payload.update(overrides)
    return payload


def project_with_plan(client, tasks):
    project = create_project(client, "草案项目")
    spec = create_spec(client, project["id"], spec_content(requirements=[requirement("R1")]))
    response = create_plan(client, project["id"], spec["id"], tasks)
    assert response.status_code == 201, response.text
    return project, spec, response.json()["revision"]["id"]


def preview(client, project_id: str, plan_revision_id: str | None, body: dict):
    payload = {"draft": body}
    if plan_revision_id is not None:
        payload["plan_revision_id"] = plan_revision_id
    return client.post(
        f"/api/v1/projects/{project_id}/workflow-plan-drafts/preview", json=payload
    )


def test_preview_expands_draft_without_persisting(client) -> None:
    project, _, revision_id = project_with_plan(
        client,
        [
            task("T01", inputs=(input_spec("R1"),)),
            task("T02", deps=("T01",), inputs=(input_task("T01"),), stage="build",
                 category="build", role="engineer"),
        ],
    )
    body = draft(
        [
            plan_node("start", "start"),
            plan_node("T01", "task", task_refs=["T01"]),
            plan_node("T02", "task", task_refs=["T02"]),
            plan_node("end", "end"),
        ],
        [
            {"source_node_id": "start", "target_node_id": "T01"},
            {"source_node_id": "T01", "target_node_id": "T02"},
            {"source_node_id": "T02", "target_node_id": "end"},
        ],
        declared_outputs={"T02": ["summary"]},
    )

    response = preview(client, project["id"], revision_id, body)

    assert response.status_code == 200, response.text
    preview_body = response.json()
    definition = preview_body["definition"]
    assert [item["type"] for item in definition["nodes"]] == ["start", "task", "task", "end"]
    t02 = next(item for item in definition["nodes"] if item["node_id"] == "T02")
    assert t02["config"]["assigned_role"] == "engineer"
    assert t02["outputs"][0]["fields"] == ["doc", "summary"]
    assert [binding["source"]["kind"] for binding in definition["data_bindings"]] == [
        "spec_field", "node_output",
    ]
    assert [item["source_node_id"] for item in definition["outputs"]] == ["T02"]
    assert preview_body["validation_report"]["valid"] is True
    assert preview_body["validation_report"]["readiness"]["execution_ready"] is False

    # 同一草案重复预览身份稳定，且不落库
    again = preview(client, project["id"], revision_id, body)
    assert again.json()["definition"]["workflow_id"] == definition["workflow_id"]
    assert client.get(f"/api/v1/workflows/{definition['workflow_id']}").status_code == 404


def test_preview_reports_validation_issues_without_raising(client) -> None:
    project, _, revision_id = project_with_plan(client, [task("T01")])
    body = draft(
        [
            plan_node("start", "start"),
            plan_node("T01", "task", task_refs=["T01"]),
            plan_node("end", "end"),
        ],
        [
            {"source_node_id": "start", "target_node_id": "T01"},
            {"source_node_id": "T01", "target_node_id": "end"},
        ],
        data_bindings=[
            {
                "binding_id": "b1",
                "source": {"kind": "node_output", "node_id": "T01", "field": "missing"},
                "target": {"node_id": "end", "field": "input"},
            }
        ],
    )

    response = preview(client, project["id"], revision_id, body)

    assert response.status_code == 200, response.text
    report = response.json()["validation_report"]
    assert report["valid"] is False
    assert [issue["code"] for issue in report["errors"]] == ["INVALID_BINDING"]


def test_preview_requires_plan_for_task_nodes(client) -> None:
    project = create_project(client, "无计划项目")
    create_spec(client, project["id"], spec_content(requirements=[requirement("R1")]))
    body = draft(
        [plan_node("start", "start"), plan_node("T01", "task", task_refs=["T01"]), plan_node("end", "end")],
        [
            {"source_node_id": "start", "target_node_id": "T01"},
            {"source_node_id": "T01", "target_node_id": "end"},
        ],
    )

    response = preview(client, project["id"], None, body)

    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["issues"][0]["code"] == "INVALID_NODE_CONFIG"
    assert error["issues"][0]["path"] == "/plan_revision_id"
    assert "plan_revision_id" in error["message"]


def test_preview_rejects_task_outside_plan(client) -> None:
    project, _, revision_id = project_with_plan(client, [task("T01")])
    body = draft(
        [plan_node("start", "start"), plan_node("T99", "task", task_refs=["T99"]), plan_node("end", "end")],
        [
            {"source_node_id": "start", "target_node_id": "T99"},
            {"source_node_id": "T99", "target_node_id": "end"},
        ],
    )

    response = preview(client, project["id"], revision_id, body)

    assert response.status_code == 422, response.text
    assert "不在该计划版本中" in response.json()["error"]["issues"][0]["message"]


def test_preview_requires_explicit_port_for_branch_node(client) -> None:
    project, _, revision_id = project_with_plan(client, [task("T01")])
    body = draft(
        [
            plan_node("start", "start"),
            plan_node("gate", "condition", config={"expression": "ok"}),
            plan_node("end", "end"),
        ],
        [
            {"source_node_id": "start", "target_node_id": "gate"},
            {"source_node_id": "gate", "target_node_id": "end"},
        ],
    )

    response = preview(client, project["id"], revision_id, body)

    assert response.status_code == 422, response.text
    issues = response.json()["error"]["issues"]
    assert issues[0]["code"] == "EDGE_PORT_UNKNOWN"


def test_preview_rejects_cross_project_plan(client) -> None:
    project, _, revision_id = project_with_plan(client, [task("T01")])
    other = create_project(client, "另一个项目")
    body = draft(
        [plan_node("start", "start"), plan_node("T01", "task", task_refs=["T01"]), plan_node("end", "end")],
        [
            {"source_node_id": "start", "target_node_id": "T01"},
            {"source_node_id": "T01", "target_node_id": "end"},
        ],
    )

    response = preview(client, other["id"], revision_id, body)

    assert response.status_code == 422, response.text
    assert response.json()["error"]["issues"][0]["code"] == "SOURCE_MISMATCH"


def plan_node_many(count: int, stages: tuple[str, ...] = ("design", "build", "verify")) -> list[dict]:
    return [
        task(
            f"T{index:02d}",
            stage=stages[min((index - 1) * len(stages) // count, len(stages) - 1)],
            category="design",
            role="architect",
        )
        for index in range(1, count + 1)
    ]


def test_generate_deterministic_folds_large_plan_into_modules(client) -> None:
    project, _, revision_id = project_with_plan(client, plan_node_many(9))

    response = client.post(
        f"/api/v1/projects/{project['id']}/workflow-plans",
        json={"plan_revision_id": revision_id, "mode": "deterministic"},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert [module["module_id"] for module in body["draft"]["module_plan"]] == [
        "mod-design", "mod-build", "mod-verify",
    ]
    assert [node["type"] for node in body["definition"]["nodes"]] == [
        "start", "subflow", "subflow", "subflow", "end",
    ]
    assert body["validation_report"]["valid"] is True


def test_generate_deterministic_keeps_small_plan_flat(client) -> None:
    project, _, revision_id = project_with_plan(client, [task("T01"), task("T02", deps=("T01",))])

    response = client.post(
        f"/api/v1/projects/{project['id']}/workflow-plans",
        json={"plan_revision_id": revision_id, "mode": "deterministic"},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["draft"]["module_plan"] == []
    assert [node["type"] for node in body["definition"]["nodes"]] == [
        "start", "task", "task", "end",
    ]


def test_generate_real_without_credentials_returns_model_failed(client) -> None:
    project, _, revision_id = project_with_plan(client, [task("T01")])

    response = client.post(
        f"/api/v1/projects/{project['id']}/workflow-plans",
        json={"plan_revision_id": revision_id, "mode": "real"},
    )

    assert response.status_code == 502, response.text
    assert response.json()["error"]["code"] == "MODEL_FAILED"
    assert "凭据" in response.json()["error"]["message"]


def test_generate_test_mode_uses_fixture_engine(tmp_path) -> None:
    from app.main import create_app
    from api_support import StubEngine, StubWorkflowPlanEngine, default_proposals, make_settings

    draft = {
        "title": "模型草案",
        "rationale": "来自 fixture",
        "inputs": [],
        "nodes": [
            {"node_id": "start", "node_type": "start", "name": "开始"},
            {"node_id": "T01", "node_type": "task", "name": "任务", "task_refs": ["T01"]},
            {"node_id": "end", "node_type": "end", "name": "结束"},
        ],
        "edges": [
            {"source_node_id": "start", "target_node_id": "T01"},
            {"source_node_id": "T01", "target_node_id": "end"},
        ],
        "data_bindings": [],
        "declared_outputs": {},
        "module_plan": [],
    }
    app = create_app(
        make_settings(tmp_path),
        StubEngine(default_proposals()),
        StubWorkflowPlanEngine({"demo": draft}),
    )
    with TestClient(app) as client:
        project, _, revision_id = project_with_plan(client, [task("T01")])
        response = client.post(
            f"/api/v1/projects/{project['id']}/workflow-plans",
            json={"plan_revision_id": revision_id, "mode": "test", "fixture_id": "demo"},
        )

    assert response.status_code == 200, response.text
    assert response.json()["draft"]["title"] == "模型草案"
    assert response.json()["validation_report"]["valid"] is True


def test_apply_draft_is_idempotent_for_same_draft(client) -> None:
    project, _, revision_id = project_with_plan(client, plan_node_many(9))
    generated = client.post(
        f"/api/v1/projects/{project['id']}/workflow-plans",
        json={"plan_revision_id": revision_id, "mode": "deterministic"},
    )
    assert generated.status_code == 200, generated.text
    draft = generated.json()["draft"]

    response = client.post(
        f"/api/v1/projects/{project['id']}/workflow-plan-drafts/apply",
        json={"plan_revision_id": revision_id, "draft": draft},
    )

    assert response.status_code == 201, response.text
    workflow = response.json()
    assert workflow["revision"] == 1
    assert len(workflow["definition"]["modules"]) == 3
    assert client.get(f"/api/v1/workflows/{workflow['id']}").status_code == 200

    # 同一份草案再应用一次：直接返回既有草稿，不再报「已经应用过」或占用新版本。
    again = client.post(
        f"/api/v1/projects/{project['id']}/workflow-plan-drafts/apply",
        json={"plan_revision_id": revision_id, "draft": draft},
    )
    assert again.status_code == 201, again.text
    assert again.json()["id"] == workflow["id"]
    assert again.json()["revision"] == 1


def test_apply_draft_overwrites_existing_draft_for_same_plan(client) -> None:
    project, _, revision_id = project_with_plan(client, plan_node_many(9))
    generated = client.post(
        f"/api/v1/projects/{project['id']}/workflow-plans",
        json={"plan_revision_id": revision_id, "mode": "deterministic"},
    )
    assert generated.status_code == 200, generated.text
    draft = generated.json()["draft"]

    first = client.post(
        f"/api/v1/projects/{project['id']}/workflow-plan-drafts/apply",
        json={"plan_revision_id": revision_id, "draft": draft},
    )
    assert first.status_code == 201, first.text
    workflow = first.json()

    frozen = client.post(
        f"/api/v1/workflows/{workflow['id']}/versions",
        json={"expected_revision": workflow["revision"], "name": "v1 冻结"},
    )
    assert frozen.status_code == 201, frozen.text

    # 同一计划版本生成了一份不同的草案：应用时覆盖既有草稿，不新建第二份。
    changed = {**draft, "module_plan": [dict(module) for module in draft["module_plan"]]}
    changed["module_plan"][0]["name"] = "设计阶段改"
    before = client.get(f"/api/v1/workflows/{workflow['id']}").json()["revision"]
    second = client.post(
        f"/api/v1/projects/{project['id']}/workflow-plan-drafts/apply",
        json={"plan_revision_id": revision_id, "draft": changed},
    )

    assert second.status_code == 201, second.text
    overwritten = second.json()
    assert overwritten["id"] == workflow["id"]
    assert overwritten["revision"] == before + 1
    assert overwritten["definition"]["modules"][0]["name"] == "设计阶段改"

    # 覆盖后再应用同一份草案：内容一致，不再占用新版本。
    repeated = client.post(
        f"/api/v1/projects/{project['id']}/workflow-plan-drafts/apply",
        json={"plan_revision_id": revision_id, "draft": changed},
    )
    assert repeated.status_code == 201, repeated.text
    assert repeated.json()["revision"] == overwritten["revision"]

    # 冻结版本挂在同一个 workflow_id 上，覆盖草稿不会丢历史。
    versions = client.get(f"/api/v1/workflows/{workflow['id']}/versions")
    assert versions.status_code == 200, versions.text
    assert [item["name"] for item in versions.json()["items"]] == ["v1 冻结"]


def test_apply_draft_as_application_runtime(client) -> None:
    project, _, revision_id = project_with_plan(client, plan_node_many(9))
    generated = client.post(
        f"/api/v1/projects/{project['id']}/workflow-plans",
        json={"plan_revision_id": revision_id, "mode": "deterministic"},
    )
    assert generated.status_code == 200, generated.text
    draft = generated.json()["draft"]

    response = client.post(
        f"/api/v1/projects/{project['id']}/workflow-plan-drafts/apply",
        json={"plan_revision_id": revision_id, "draft": draft,
              "workflow_type": "application_runtime"},
    )

    assert response.status_code == 201, response.text
    assert response.json()["workflow_type"] == "application_runtime"
    # 同一草案还能以构建期类型再应用一次，两份草稿并存。
    development = client.post(
        f"/api/v1/projects/{project['id']}/workflow-plan-drafts/apply",
        json={"plan_revision_id": revision_id, "draft": draft},
    )
    assert development.status_code == 201, development.text
    assert development.json()["workflow_type"] == "software_development"
    assert development.json()["id"] != response.json()["id"]


def test_apply_rejects_invalid_draft(client) -> None:
    project, _, revision_id = project_with_plan(client, [task("T01")])
    body = draft(
        [plan_node("start", "start"), plan_node("T01", "task", task_refs=["T01"])],
        [{"source_node_id": "start", "target_node_id": "T01"}],
    )

    response = client.post(
        f"/api/v1/projects/{project['id']}/workflow-plan-drafts/apply",
        json={"plan_revision_id": revision_id, "draft": body},
    )

    assert response.status_code == 422, response.text
    assert any(issue["code"] == "NODE_COUNT" for issue in response.json()["error"]["issues"])


def test_preview_reports_missing_required_config_per_field(client) -> None:
    project, _, revision_id = project_with_plan(client, [task("T01")])
    body = draft(
        [
            plan_node("start", "start"),
            plan_node("T01", "task", task_refs=["T01"]),
            plan_node("brief", "llm"),
            plan_node("end", "end"),
        ],
        [
            {"source_node_id": "start", "target_node_id": "T01"},
            {"source_node_id": "T01", "target_node_id": "brief"},
            {"source_node_id": "brief", "target_node_id": "end"},
        ],
    )

    response = preview(client, project["id"], revision_id, body)

    assert response.status_code == 422, response.text
    issues = response.json()["error"]["issues"]
    assert {issue["path"] for issue in issues} == {
        "/draft/nodes/2/config/model_ref",
        "/draft/nodes/2/config/prompt_template",
    }
    assert {issue["code"] for issue in issues} == {"INVALID_NODE_CONFIG"}


def test_preview_accepts_config_that_satisfies_schema(client) -> None:
    project, _, revision_id = project_with_plan(client, [task("T01")])
    body = draft(
        [
            plan_node("start", "start"),
            plan_node("T01", "task", task_refs=["T01"]),
            plan_node(
                "brief",
                "llm",
                config={"model_ref": "demo-model", "prompt_template": "汇总 {{input}}"},
            ),
            plan_node("end", "end"),
        ],
        [
            {"source_node_id": "start", "target_node_id": "T01"},
            {"source_node_id": "T01", "target_node_id": "brief"},
            {"source_node_id": "brief", "target_node_id": "end"},
        ],
    )

    response = preview(client, project["id"], revision_id, body)

    assert response.status_code == 200, response.text
    report = response.json()["validation_report"]
    assert report["valid"] is True
    # 声明型节点没有执行器，只能落草稿
    assert report["readiness"]["execution_ready"] is False


def test_modify_is_rejected_outside_real_mode(client) -> None:
    project, _, revision_id = project_with_plan(client, [task("T01")])
    previous = draft(
        [
            plan_node("start", "start"),
            plan_node("T01", "task", task_refs=["T01"]),
            plan_node("end", "end"),
        ],
        [
            {"source_node_id": "start", "target_node_id": "T01"},
            {"source_node_id": "T01", "target_node_id": "end"},
        ],
    )

    response = client.post(
        f"/api/v1/projects/{project['id']}/workflow-plans",
        json={
            "plan_revision_id": revision_id,
            "mode": "deterministic",
            "previous_draft": previous,
            "feedback": "把结束节点改名为交付",
        },
    )

    assert response.status_code == 422, response.text
    assert response.json()["error"]["issues"][0]["code"] == "PLAN_MODE_UNSUPPORTED"


def test_feedback_requires_previous_draft(client) -> None:
    project, _, revision_id = project_with_plan(client, [task("T01")])

    response = client.post(
        f"/api/v1/projects/{project['id']}/workflow-plans",
        json={"plan_revision_id": revision_id, "mode": "real", "feedback": "拆分任务"},
    )

    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "VALIDATION_FAILED"
