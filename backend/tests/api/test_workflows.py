"""工作流 API 验收：注册表、创建、保存 CAS、校验、冻结、版本与导出。"""

from __future__ import annotations

from uuid import uuid4

from api_support import create_plan, create_project, create_spec, requirement, spec_content, task


def workflow_plan(client, count: int = 9):
    """生成一份需求全覆盖的计划版本：任务按 design/build/verify 三阶段均分。"""

    project = create_project(client, "工作流项目")
    spec = create_spec(client, project["id"], spec_content(requirements=[requirement("R1")]))
    stages = ("design", "build", "verify")
    tasks = [
        task(
            f"T{index:02d}",
            stage=stages[(index - 1) * 3 // count] if count else "design",
            reqs=("R1",),
        )
        for index in range(1, count + 1)
    ]
    response = create_plan(client, project["id"], spec["id"], tasks)
    assert response.status_code == 201, response.text
    return project, spec, response.json()["revision"]["id"], tasks


def draft_for(client, **overrides):
    project, spec, revision_id, tasks = workflow_plan(client)
    body = {"plan_revision_id": revision_id, **overrides}
    response = client.post(f"/api/v1/projects/{project['id']}/workflows", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def test_node_registry_lists_typed_nodes_without_credentials(client) -> None:
    response = client.get("/api/v1/node-registry")

    assert response.status_code == 200
    document = response.json()
    types = [item["type"] for item in document["nodes"]]
    assert types == [
        "start", "task", "llm", "agent", "multi_agent", "tool", "knowledge_retrieval",
        "code", "http", "condition", "human", "merge", "loop", "subflow", "end",
    ]
    assert "api_key" not in response.text.lower()
    assert "secret" not in response.text.lower()
    resources = {(item["kind"], item["ref"]) for item in document["resources"]}
    assert ("model", "deepseek-chat") in resources


def test_create_draft_folds_large_plan_into_modules(client) -> None:
    draft = draft_for(client)

    definition = draft["definition"]
    assert [node["type"] for node in definition["nodes"]] == [
        "start", "subflow", "subflow", "subflow", "end",
    ]
    assert [module["module_id"] for module in definition["modules"]] == [
        "mod-design", "mod-build", "mod-verify",
    ]
    assert draft["revision"] == 1
    assert draft["validation_report"]["valid"] is True
    assert draft["validation_report"]["readiness"]["config_complete"] is True
    assert draft["validation_report"]["readiness"]["execution_ready"] is False


def test_small_plan_stays_flat(client) -> None:
    project, spec, revision_id, _ = workflow_plan(client, count=3)
    response = client.post(
        f"/api/v1/projects/{project['id']}/workflows",
        json={"plan_revision_id": revision_id},
    )

    assert response.status_code == 201, response.text
    definition = response.json()["definition"]
    assert {node["type"] for node in definition["nodes"]} == {"start", "task", "end"}
    assert definition["modules"] == []


def test_get_draft_and_save_with_cas(client) -> None:
    draft = draft_for(client)
    workflow_id = draft["id"]

    fetched = client.get(f"/api/v1/workflows/{workflow_id}")
    assert fetched.status_code == 200
    assert fetched.json()["definition"] == draft["definition"]

    definition = fetched.json()["definition"]
    definition["nodes"][0]["name"] = "开始（改名）"
    saved = client.put(
        f"/api/v1/workflows/{workflow_id}",
        json={"expected_revision": 1, "definition": definition},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["revision"] == 2
    assert saved.json()["definition"]["nodes"][0]["name"] == "开始（改名）"

    stale = client.put(
        f"/api/v1/workflows/{workflow_id}",
        json={"expected_revision": 1, "definition": definition},
    )
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "REVISION_CONFLICT"


def test_save_rejects_structurally_invalid_definition(client) -> None:
    draft = draft_for(client)
    definition = draft["definition"]
    definition["edges"] = []
    definition["modules"][0]["edges"] = []

    response = client.put(
        f"/api/v1/workflows/{draft['id']}",
        json={"expected_revision": 1, "definition": definition},
    )

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "VALIDATION_FAILED"
    paths = [item["path"] for item in error["issues"]]
    assert any(path == "/nodes" for path in paths)
    assert any(path.startswith("/modules/0") for path in paths)


def test_save_rejects_identity_change(client) -> None:
    draft = draft_for(client)
    definition = draft["definition"]
    definition["workflow_id"] = str(uuid4())

    response = client.put(
        f"/api/v1/workflows/{draft['id']}",
        json={"expected_revision": 1, "definition": definition},
    )

    assert response.status_code == 422
    assert response.json()["error"]["issues"][0]["code"] == "SOURCE_MISMATCH"


def test_duplicate_create_for_same_plan_is_rejected(client) -> None:
    project, spec, revision_id, _ = workflow_plan(client)
    first = client.post(
        f"/api/v1/projects/{project['id']}/workflows",
        json={"plan_revision_id": revision_id},
    )
    assert first.status_code == 201
    second = client.post(
        f"/api/v1/projects/{project['id']}/workflows",
        json={"plan_revision_id": revision_id},
    )
    assert second.status_code == 422
    assert second.json()["error"]["issues"][0]["code"] == "DUPLICATE_ID"


def test_list_drafts_finds_existing_drafts_and_isolates_projects(client) -> None:
    project, _, revision_id, _ = workflow_plan(client)
    development = client.post(
        f"/api/v1/projects/{project['id']}/workflows", json={"plan_revision_id": revision_id}
    ).json()
    runtime = client.post(
        f"/api/v1/projects/{project['id']}/workflows",
        json={"plan_revision_id": revision_id, "workflow_type": "application_runtime"},
    ).json()
    other = create_project(client, "另一个项目")

    page = client.get(f"/api/v1/projects/{project['id']}/workflows")
    assert page.status_code == 200, page.text
    body = page.json()
    assert {item["id"] for item in body["items"]} == {development["id"], runtime["id"]}
    assert all(item["plan_revision_id"] == revision_id for item in body["items"])
    assert all("definition" not in item for item in body["items"])
    assert client.get(f"/api/v1/projects/{other['id']}/workflows").json()["items"] == []
    assert client.get(f"/api/v1/projects/{uuid4()}/workflows").status_code == 404


def test_list_drafts_paginates_with_cursor(client) -> None:
    project, _, revision_id, _ = workflow_plan(client)
    for workflow_type in ("software_development", "application_runtime"):
        created = client.post(
            f"/api/v1/projects/{project['id']}/workflows",
            json={"plan_revision_id": revision_id, "workflow_type": workflow_type},
        )
        assert created.status_code == 201, created.text

    first = client.get(f"/api/v1/projects/{project['id']}/workflows?limit=1")
    assert first.status_code == 200
    assert len(first.json()["items"]) == 1
    assert first.json()["next_cursor"]
    second = client.get(
        f"/api/v1/projects/{project['id']}/workflows?limit=1&cursor={first.json()['next_cursor']}"
    )
    assert second.status_code == 200, second.text
    assert len(second.json()["items"]) == 1
    assert second.json()["items"][0]["id"] != first.json()["items"][0]["id"]
    assert second.json()["next_cursor"] is None


def test_application_runtime_draft_coexists_with_development_draft(client) -> None:
    project, _, revision_id, _ = workflow_plan(client)
    development = client.post(
        f"/api/v1/projects/{project['id']}/workflows",
        json={"plan_revision_id": revision_id},
    )
    assert development.status_code == 201
    assert development.json()["workflow_type"] == "software_development"

    runtime = client.post(
        f"/api/v1/projects/{project['id']}/workflows",
        json={"plan_revision_id": revision_id, "workflow_type": "application_runtime"},
    )
    assert runtime.status_code == 201, runtime.text
    assert runtime.json()["workflow_type"] == "application_runtime"
    # 两种类型的身份不同，计划图相同；保存时类型不可改。
    assert runtime.json()["id"] != development.json()["id"]
    assert runtime.json()["definition"]["nodes"] == development.json()["definition"]["nodes"]

    saved = client.put(f"/api/v1/workflows/{runtime.json()['id']}", json={
        "expected_revision": runtime.json()["revision"],
        "definition": runtime.json()["definition"],
    })
    assert saved.status_code == 200, saved.text
    assert saved.json()["workflow_type"] == "application_runtime"

    mismatched = dict(development.json()["definition"], workflow_id=runtime.json()["id"],
                      workflow_type="software_development")
    rejected = client.put(f"/api/v1/workflows/{runtime.json()['id']}", json={
        "expected_revision": saved.json()["revision"],
        "definition": mismatched,
    })
    assert rejected.status_code == 422
    assert "workflow_type" in rejected.text

    repeated = client.post(
        f"/api/v1/projects/{project['id']}/workflows",
        json={"plan_revision_id": revision_id},
    )
    assert repeated.status_code == 422
    assert repeated.json()["error"]["issues"][0]["code"] == "DUPLICATE_ID"


def test_unknown_plan_revision_is_404(client) -> None:
    project = create_project(client, "空项目")
    response = client.post(
        f"/api/v1/projects/{project['id']}/workflows",
        json={"plan_revision_id": str(uuid4())},
    )
    assert response.status_code == 404


def test_stateless_validation_matches_saved_report(client) -> None:
    draft = draft_for(client)
    ok = client.post(
        "/api/v1/workflow-definitions/validate",
        json={"definition": draft["definition"], "requirement_ids": ["R1"]},
    )
    assert ok.status_code == 200
    assert ok.json()["valid"] is True

    broken_definition = draft["definition"]
    broken_definition["nodes"] = broken_definition["nodes"][:1]
    broken_definition["edges"] = []
    broken_definition["modules"] = []
    broken = client.post(
        "/api/v1/workflow-definitions/validate",
        json={"definition": broken_definition},
    )
    assert broken.status_code == 200
    assert broken.json()["valid"] is False
    assert broken.json()["errors"]


def test_freeze_list_and_read_versions(client) -> None:
    draft = draft_for(client)
    workflow_id = draft["id"]

    frozen = client.post(
        f"/api/v1/workflows/{workflow_id}/versions",
        json={"expected_revision": 1, "name": "首个版本"},
    )
    assert frozen.status_code == 201, frozen.text
    version = frozen.json()
    assert version["revision"] == 1
    assert version["name"] == "首个版本"
    assert version["definition"]["workflow_id"] == workflow_id

    again = client.post(
        f"/api/v1/workflows/{workflow_id}/versions",
        json={"expected_revision": 1},
    )
    assert again.status_code == 201
    assert again.json()["id"] == version["id"]

    listing = client.get(f"/api/v1/workflows/{workflow_id}/versions")
    assert listing.status_code == 200
    items = listing.json()["items"]
    assert len(items) == 1
    assert items[0]["input_hash"] == version["input_hash"]

    fetched = client.get(f"/api/v1/workflow-versions/{version['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["definition"] == version["definition"]


def test_freeze_requires_current_revision(client) -> None:
    draft = draft_for(client)
    response = client.post(
        f"/api/v1/workflows/{draft['id']}/versions",
        json={"expected_revision": 2},
    )
    assert response.status_code == 409


def test_export_returns_definition_and_report(client) -> None:
    draft = draft_for(client)
    response = client.get(f"/api/v1/workflows/{draft['id']}/export")

    assert response.status_code == 200
    bundle = response.json()
    assert bundle["schema_version"] == "1.0"
    assert bundle["definition"]["workflow_id"] == draft["id"]
    assert bundle["validation_report"]["input_hash"] == draft["validation_report"]["input_hash"]


def test_unknown_workflow_is_404(client) -> None:
    response = client.get(f"/api/v1/workflows/{uuid4()}")
    assert response.status_code == 404


def test_import_rebuilds_identity_and_recomputes_report(client) -> None:
    draft = draft_for(client)
    exported = client.get(f"/api/v1/workflows/{draft['id']}/export").json()
    project = create_project(client, "导入目标")

    response = client.post(
        f"/api/v1/projects/{project['id']}/workflows/import",
        json={
            "definition": exported["definition"],
            "validation_report": exported["validation_report"],
            "name": "导入副本",
        },
    )

    assert response.status_code == 201, response.text
    imported = response.json()
    assert imported["id"] != draft["id"]
    assert imported["project_id"] == project["id"]
    assert imported["revision"] == 1
    assert imported["name"] == "导入副本"
    assert imported["plan_revision_id"] is None
    assert imported["definition"]["workflow_id"] == imported["id"]
    assert imported["validation_report"]["valid"] is True

    stored = client.get(f"/api/v1/workflows/{imported['id']}")
    assert stored.status_code == 200
    assert stored.json()["definition"]["workflow_id"] == imported["id"]


def test_import_ignores_client_claim_and_rejects_invalid_definition(client) -> None:
    draft = draft_for(client)
    definition = draft["definition"]
    definition["edges"] = []
    definition["modules"][0]["edges"] = []
    project = create_project(client, "导入目标")

    response = client.post(
        f"/api/v1/projects/{project['id']}/workflows/import",
        json={"definition": definition, "validation_report": draft["validation_report"]},
    )

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "VALIDATION_FAILED"
    assert any(item["path"] == "/nodes" for item in error["issues"])


def test_import_to_unknown_project_is_404(client) -> None:
    draft = draft_for(client)
    response = client.post(
        f"/api/v1/projects/{uuid4()}/workflows/import",
        json={"definition": draft["definition"]},
    )
    assert response.status_code == 404


def test_restore_version_overwrites_draft(client) -> None:
    draft = draft_for(client)
    workflow_id = draft["id"]
    original_name = draft["definition"]["nodes"][0]["name"]
    version = client.post(
        f"/api/v1/workflows/{workflow_id}/versions",
        json={"expected_revision": 1},
    ).json()

    definition = draft["definition"]
    definition["nodes"][0]["name"] = "开始（改名）"
    saved = client.put(
        f"/api/v1/workflows/{workflow_id}",
        json={"expected_revision": 1, "definition": definition},
    )
    assert saved.status_code == 200
    assert saved.json()["revision"] == 2

    restored = client.post(
        f"/api/v1/workflows/{workflow_id}/restore",
        json={"version_id": version["id"], "expected_revision": 2},
    )

    assert restored.status_code == 200, restored.text
    body = restored.json()
    assert body["revision"] == 3
    assert body["definition"]["nodes"][0]["name"] == original_name
    assert body["definition"]["revision"] == 3

    still_frozen = client.get(f"/api/v1/workflow-versions/{version['id']}")
    assert still_frozen.status_code == 200
    assert still_frozen.json()["definition"]["nodes"][0]["name"] == original_name


def test_restore_requires_current_revision(client) -> None:
    draft = draft_for(client)
    version = client.post(
        f"/api/v1/workflows/{draft['id']}/versions",
        json={"expected_revision": 1},
    ).json()

    response = client.post(
        f"/api/v1/workflows/{draft['id']}/restore",
        json={"version_id": version["id"], "expected_revision": 5},
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "REVISION_CONFLICT"


def test_restore_rejects_foreign_version(client) -> None:
    first = draft_for(client)
    second = draft_for(client)
    foreign = client.post(
        f"/api/v1/workflows/{second['id']}/versions",
        json={"expected_revision": 1},
    ).json()

    response = client.post(
        f"/api/v1/workflows/{first['id']}/restore",
        json={"version_id": foreign["id"], "expected_revision": 1},
    )

    assert response.status_code == 404


def test_workflow_layout_starts_empty_and_uses_its_own_cas(client) -> None:
    draft = draft_for(client)
    path = f"/api/v1/workflows/{draft['id']}/layout"

    initial = client.get(path)
    assert initial.status_code == 200
    assert initial.json() == {
        "workflow_id": draft["id"], "revision": 0, "positions": {},
        "viewport": {"x": 0.0, "y": 0.0, "zoom": 1.0},
    }

    # 坐标键带作用域前缀，主画布与模块里的同名节点不会互相覆盖
    saved = client.put(path, json={
        "expected_revision": 0,
        "positions": {
            "main:start": {"x": 12.5, "y": -30},
            "mod-build:B01": {"x": 300, "y": 120},
        },
        "viewport": {"x": 4, "y": 8, "zoom": 1.25},
    })
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["revision"] == 1
    assert body["positions"] == {
        "main:start": {"x": 12.5, "y": -30.0},
        "mod-build:B01": {"x": 300.0, "y": 120.0},
    }
    assert body["viewport"]["zoom"] == 1.25

    # 布局是独立 CAS：既不改变工作流版本，也不会被工作流保存覆盖
    draft_after = client.get(f"/api/v1/workflows/{draft['id']}").json()
    assert draft_after["revision"] == draft["revision"]
    assert client.get(path).json()["positions"] == body["positions"]

    stale = client.put(path, json={
        "expected_revision": 0, "positions": {}, "viewport": {"x": 0, "y": 0, "zoom": 1},
    })
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "REVISION_CONFLICT"

    invalid_key = client.put(path, json={
        "expected_revision": 1,
        "positions": {"bad key": {"x": 0, "y": 0}},
        "viewport": {"x": 0, "y": 0, "zoom": 1},
    })
    assert invalid_key.status_code == 422
    assert invalid_key.json()["error"]["code"] == "VALIDATION_FAILED"


def test_workflow_layout_requires_existing_workflow(client) -> None:
    response = client.get(f"/api/v1/workflows/{uuid4()}/layout")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"


def test_save_uses_configured_capabilities_for_resource_bindings(client) -> None:
    project, _, revision_id, _ = workflow_plan(client, count=1)
    created = client.post(
        f"/api/v1/projects/{project['id']}/workflows",
        json={"plan_revision_id": revision_id},
    )
    assert created.status_code == 201, created.text
    draft = created.json()

    def definition(model_ref: str) -> dict:
        return {
            "workflow_id": draft["id"],
            "schema_version": "1.0",
            "project_id": project["id"],
            "workflow_type": "software_development",
            "nodes": [
                {"node_id": "start", "type": "start", "name": "开始", "config": {"inputs": []},
                 "outputs": [{"port": "out"}]},
                {"node_id": "L1", "type": "llm", "name": "总结",
                 "config": {"model_ref": model_ref, "prompt_template": "总结 {{input}}"},
                 "requirement_refs": ["R1"],
                 "inputs": [{"port": "in"}], "outputs": [{"port": "text"}]},
                {"node_id": "end", "type": "end", "name": "结束", "config": {},
                 "inputs": [{"port": "in"}]},
            ],
            "edges": [
                {"source_node_id": "start", "source_port": "out",
                 "target_node_id": "L1", "target_port": "in"},
                {"source_node_id": "L1", "source_port": "text",
                 "target_node_id": "end", "target_port": "in"},
            ],
            "data_bindings": [],
            "resource_bindings": [
                {"binding_id": "r-1", "node_id": "L1", "kind": "model", "ref": model_ref},
            ],
            "modules": [],
            "inputs": [],
            "outputs": [],
            "execution_policy": {},
            "revision": draft["revision"],
        }

    saved = client.put(f"/api/v1/workflows/{draft['id']}", json={
        "expected_revision": draft["revision"],
        "definition": definition("deepseek-chat"),
    })
    assert saved.status_code == 200, saved.text
    report = saved.json()["validation_report"]
    assert report["valid"] is True
    assert "EXECUTOR_NOT_WIRED" not in {item["code"] for item in report["warnings"]}
    assert saved.json()["definition"]["resource_bindings"][0]["ref"] == "deepseek-chat"

    unknown = client.put(f"/api/v1/workflows/{draft['id']}", json={
        "expected_revision": saved.json()["revision"],
        "definition": definition("not-registered"),
    })
    assert unknown.status_code == 422
    assert "INVALID_RESOURCE_BINDING" in unknown.text
