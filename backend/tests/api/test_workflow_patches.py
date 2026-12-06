"""工作流局部修改 API 验收（P4）：预览不落库、整体回滚、CAS 与字段锁定。"""

from __future__ import annotations

from uuid import uuid4

from api_support import StubWorkflowPlanEngine
from flowstudio_contracts import RunError, RunFailureCode
from flowstudio_contracts.api import WorkflowPatch
from app.providers.base import WorkflowPatchSuggestionOutcome

from test_workflows import draft_for


def task_id(draft) -> str:
    return next(node["node_id"] for node in draft["definition"]["nodes"]
                if node.get("type") == "task")


def rename(draft, name: str = "局部改名") -> dict:
    return {"op": "rename_node", "scope": "main", "node_id": task_id(draft), "name": name}


def body(draft, operations: list[dict], **overrides) -> dict:
    return {
        "workflow_id": draft["id"],
        "expected_revision": draft["revision"],
        "operations": operations,
        **overrides,
    }


def get_draft(client, draft):
    response = client.get(f"/api/v1/workflows/{draft['id']}")
    assert response.status_code == 200
    return response.json()


def test_patch_preview_is_read_only(client) -> None:
    draft = draft_for(client, max_inline_tasks=12)
    response = client.post(
        f"/api/v1/workflows/{draft['id']}/patch/preview", json=body(draft, [rename(draft)])
    )
    assert response.status_code == 200, response.text
    preview = response.json()
    assert preview["workflow_id"] == draft["id"]
    assert preview["before"]["node_count"] == preview["after"]["node_count"]
    assert preview["before"]["error_count"] == preview["after"]["error_count"]
    assert get_draft(client, draft)["revision"] == draft["revision"]


def test_patch_apply_updates_definition_once(client) -> None:
    draft = draft_for(client, max_inline_tasks=12)
    response = client.post(
        f"/api/v1/workflows/{draft['id']}/patch", json=body(draft, [rename(draft)])
    )
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved["revision"] == draft["revision"] + 1
    updated = get_draft(client, draft)
    assert updated["revision"] == saved["revision"]
    assert next(node["name"] for node in updated["definition"]["nodes"]
                if node["node_id"] == task_id(draft)) == "局部改名"


def test_patch_requires_current_revision(client) -> None:
    draft = draft_for(client, max_inline_tasks=12)
    payload = body(draft, [rename(draft)], expected_revision=draft["revision"] + 1)
    response = client.post(f"/api/v1/workflows/{draft['id']}/patch", json=payload)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "REVISION_CONFLICT"
    assert get_draft(client, draft)["revision"] == draft["revision"]


def test_locked_field_cannot_be_overwritten(client) -> None:
    draft = draft_for(client, max_inline_tasks=12)
    payload = body(draft, [rename(draft)], locked_fields=[
        {"scope": "main", "node_id": task_id(draft), "field": "name"},
    ])
    response = client.post(f"/api/v1/workflows/{draft['id']}/patch", json=payload)
    assert response.status_code == 422
    codes = [item["code"] for item in response.json()["error"]["issues"]]
    assert "PATCH_LOCKED_FIELD" in codes
    assert get_draft(client, draft)["revision"] == draft["revision"]


def test_failed_operation_rolls_back_whole_patch(client) -> None:
    draft = draft_for(client, max_inline_tasks=12)
    duplicate = draft["definition"]["edges"][0]
    payload = body(draft, [
        rename(draft),
        {"op": "connect", "scope": "main", "edge": duplicate},
    ])
    response = client.post(f"/api/v1/workflows/{draft['id']}/patch", json=payload)
    assert response.status_code == 422
    codes = [item["code"] for item in response.json()["error"]["issues"]]
    assert "DUPLICATE_EDGE" in codes
    after = get_draft(client, draft)
    assert after["revision"] == draft["revision"]
    assert next(node["name"] for node in after["definition"]["nodes"]
                if node["node_id"] == task_id(draft)) != "局部改名"


def test_patch_rejects_foreign_workflow_id(client) -> None:
    draft = draft_for(client, max_inline_tasks=12)
    payload = body(draft, [rename(draft)], workflow_id=str(uuid4()))
    response = client.post(f"/api/v1/workflows/{draft['id']}/patch", json=payload)
    assert response.status_code == 422
    assert "SOURCE_MISMATCH" in [item["code"] for item in response.json()["error"]["issues"]]


def test_hundred_consecutive_patches_keep_revision_monotonic(client) -> None:
    draft = draft_for(client, max_inline_tasks=12)
    current = draft
    for index in range(100):
        response = client.post(
            f"/api/v1/workflows/{current['id']}/patch",
            json=body(current, [rename(current, f"P4-{index}")]),
        )
        assert response.status_code == 200, response.text
        assert response.json()["revision"] == current["revision"] + 1
        current = response.json()
    assert current["revision"] == draft["revision"] + 100


# ---------------- P4 收尾：模型侧产出操作序列（suggest） ----------------


class SuggestEngine(StubWorkflowPlanEngine):
    """返回预置补丁建议的引擎；其余行为与桩引擎一致。"""

    def __init__(self, patch=None, error=None) -> None:
        super().__init__()
        self._patch = patch
        self._error = error
        self.instructions: list[str] = []

    def suggest_patch(self, *, definition, instruction, timeout_seconds):
        self.instructions.append(instruction)
        if self._error is not None:
            return WorkflowPatchSuggestionOutcome(error=self._error)
        return WorkflowPatchSuggestionOutcome(patch=self._patch)


def suggestion(draft, name="模型建议名") -> WorkflowPatch:
    return WorkflowPatch.model_validate({
        "workflow_id": draft["id"],
        "expected_revision": 1,  # 占位；服务端会覆盖为草稿当前版本
        "operations": [{"op": "rename_node", "scope": "main",
                        "node_id": task_id(draft), "name": name}],
        "rationale": "按反馈改名",
    })


def test_suggest_patch_returns_reviewed_and_applicable_patch(tmp_path) -> None:
    from fastapi.testclient import TestClient

    from app.main import create_app
    from api_support import StubEngine, default_proposals, make_settings

    engine = SuggestEngine()
    app = create_app(make_settings(tmp_path), StubEngine(default_proposals()), engine)
    with TestClient(app) as client:
        draft = draft_for(client, max_inline_tasks=12)
        engine._patch = suggestion(draft)
        response = client.post(
            f"/api/v1/workflows/{draft['id']}/patch/suggest",
            json={"instruction": "把第一个任务改个更明确的名字"},
        )
        assert response.status_code == 200, response.text
        suggested = response.json()
        assert suggested["workflow_id"] == draft["id"]
        assert suggested["expected_revision"] == draft["revision"]
        assert suggested["operations"][0]["node_id"] == task_id(draft)
        assert engine.instructions == ["把第一个任务改个更明确的名字"]

        applied = client.post(f"/api/v1/workflows/{draft['id']}/patch", json=suggested)
        assert applied.status_code == 200, applied.text
        assert applied.json()["revision"] == draft["revision"] + 1


def test_suggest_patch_maps_engine_error_to_model_failed(tmp_path) -> None:
    from fastapi.testclient import TestClient

    from app.main import create_app
    from api_support import StubEngine, default_proposals, make_settings

    engine = SuggestEngine(error=RunError(
        code=RunFailureCode.MODEL_AUTH, message="测试环境未配置模型凭据", retryable=False,
    ))
    app = create_app(make_settings(tmp_path), StubEngine(default_proposals()), engine)
    with TestClient(app) as client:
        draft = draft_for(client, max_inline_tasks=12)
        response = client.post(
            f"/api/v1/workflows/{draft['id']}/patch/suggest",
            json={"instruction": "改一下"},
        )
        assert response.status_code == 502, response.text
        assert response.json()["error"]["code"] == "MODEL_FAILED"


def test_suggest_patch_requires_existing_workflow(tmp_path) -> None:
    from fastapi.testclient import TestClient

    from app.main import create_app
    from api_support import StubEngine, default_proposals, make_settings

    engine = SuggestEngine()
    app = create_app(make_settings(tmp_path), StubEngine(default_proposals()), engine)
    with TestClient(app) as client:
        response = client.post(
            f"/api/v1/workflows/{uuid4()}/patch/suggest",
            json={"instruction": "改一下"},
        )
        assert response.status_code == 404


def test_suggestion_failing_review_is_rejected_as_model_failed(tmp_path) -> None:
    """引擎只做存在性检查；服务端重放仍会复核，不合法的建议不返回给调用方。"""
    from fastapi.testclient import TestClient

    from app.main import create_app
    from api_support import StubEngine, default_proposals, make_settings

    class BadSuggestionEngine(SuggestEngine):
        def suggest_patch(self, *, definition, instruction, timeout_seconds):
            # 建议删除一个仍被引用的节点：引擎存在性检查放行，重放必须拦下
            doomed = next(node.node_id for node in definition.nodes if node.type.value == "task")
            patch = WorkflowPatch.model_validate({
                "workflow_id": str(definition.workflow_id), "expected_revision": 1,
                "operations": [{"op": "remove_node", "scope": "main", "node_id": doomed,
                                "edges": [], "bindings": []}],
            })
            return WorkflowPatchSuggestionOutcome(patch=patch)

    app = create_app(make_settings(tmp_path), StubEngine(default_proposals()), BadSuggestionEngine())
    with TestClient(app) as client:
        draft = draft_for(client, max_inline_tasks=12)
        response = client.post(
            f"/api/v1/workflows/{draft['id']}/patch/suggest",
            json={"instruction": "把任务删掉"},
        )
        assert response.status_code == 502, response.text
        assert "未通过服务端复核" in response.json()["error"]["message"]


def test_persisted_field_lock_blocks_patch(client) -> None:
    draft = draft_for(client, max_inline_tasks=12)
    node_id = task_id(draft)
    definition = draft["definition"]
    for node in definition["nodes"]:
        if node["node_id"] == node_id:
            node["locked_fields"] = ["name", "config.description"]
    saved = client.put(f"/api/v1/workflows/{draft['id']}", json={
        "expected_revision": draft["revision"],
        "definition": definition,
    })
    assert saved.status_code == 200, saved.text
    current = saved.json()

    rename_response = client.post(
        f"/api/v1/workflows/{current['id']}/patch",
        json=body(current, [rename(current)]),
    )
    assert rename_response.status_code == 422
    assert "PATCH_LOCKED_FIELD" in [item["code"] for item in rename_response.json()["error"]["issues"]]

    update = {
        "op": "update_node", "scope": "main", "node_id": node_id,
        "config": {"description": "试图修改"},
    }
    update_response = client.post(
        f"/api/v1/workflows/{current['id']}/patch",
        json=body(current, [update]),
    )
    assert update_response.status_code == 422
    codes = [item["code"] for item in update_response.json()["error"]["issues"]]
    assert "PATCH_LOCKED_FIELD" in codes
