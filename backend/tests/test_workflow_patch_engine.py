"""补丁建议引擎：引用校验与最多一次修复。"""

from __future__ import annotations

import json
from uuid import uuid4

from app.providers.workflow_patch import _validate_suggestion
from app.providers.workflow_plan import DefaultWorkflowPlanEngine
from flowstudio_contracts.api import WorkflowPatch
from flowstudio_contracts.workflow_nodes import WorkflowDefinition
from flowstudio_pm.types import ModelLimits, ProviderResponse

from test_workflow_plan_engine import FakeProvider, engine_with  # noqa: F401

DEFINITION = WorkflowDefinition.model_validate({
    "workflow_id": str(uuid4()),
    "workflow_type": "software_development",
    "nodes": [
        {"node_id": "start", "type": "start", "name": "开始", "config": {"inputs": []},
         "outputs": [{"port": "out"}]},
        {"node_id": "T1", "type": "task", "name": "任务一",
         "config": {"description": "做事", "assigned_role": "dev", "priority": "medium",
                    "deliverables": [{"id": "D1", "text": "结果"}],
                    "acceptance_criteria": ["完成"]},
         "inputs": [{"port": "in"}], "outputs": [{"port": "result"}]},
        {"node_id": "end", "type": "end", "name": "结束", "config": {"outputs": []},
         "inputs": [{"port": "in"}]},
    ],
    "edges": [
        {"source_node_id": "start", "source_port": "out",
         "target_node_id": "T1", "target_port": "in"},
        {"source_node_id": "T1", "source_port": "result",
         "target_node_id": "end", "target_port": "in"},
    ],
})


def patch_payload(operations: list[dict], rationale: str = "按反馈调整") -> str:
    return json.dumps({"operations": operations, "rationale": rationale}, ensure_ascii=False)


def test_unknown_reference_and_missing_edges_are_rejected() -> None:
    operations = [
        {"op": "rename_node", "scope": "main", "node_id": "nope", "name": "x"},
        {"op": "remove_node", "scope": "main", "node_id": "T1"},
        {"op": "connect", "scope": "main",
         "edge": {"source_node_id": "start", "source_port": "out",
                  "target_node_id": "start", "target_port": "out"}},
    ]
    errors = _validate_suggestion(DEFINITION, WorkflowPatch.model_validate({
        "workflow_id": str(DEFINITION.workflow_id), "expected_revision": 1,
        "operations": operations,
    }).operations)
    joined = "；".join(errors)
    assert "引用不存在的节点 nope" in joined
    assert "漏列 2 条相邻边" in joined
    assert "禁止自连" in joined


def test_repair_retries_once_then_succeeds(monkeypatch) -> None:
    good = patch_payload([
        {"op": "rename_node", "scope": "main", "node_id": "T1", "name": "改名"},
    ])
    provider = FakeProvider(["not json", good])
    monkeypatch.setattr("app.providers.workflow_patch.DeepSeekProvider",
                        lambda **kwargs: provider)
    engine = DefaultWorkflowPlanEngine(
        None, api_key="k" * 40,
        models={"deepseek-chat": ModelLimits(20000, 4096)},
        default_model="deepseek-chat",
    )
    outcome = engine.suggest_patch(
        definition=DEFINITION, instruction="改个名字", timeout_seconds=10,
    )
    assert outcome.error is None
    assert outcome.patch is not None
    assert outcome.patch.operations[0].node_id == "T1"
    assert len(provider.calls) == 2


def test_repair_stops_after_one_retry(monkeypatch) -> None:
    provider = FakeProvider(["not json", "still not json"])
    monkeypatch.setattr("app.providers.workflow_patch.DeepSeekProvider",
                        lambda **kwargs: provider)
    engine = DefaultWorkflowPlanEngine(
        None, api_key="k" * 40,
        models={"deepseek-chat": ModelLimits(20000, 4096)},
        default_model="deepseek-chat",
    )
    outcome = engine.suggest_patch(
        definition=DEFINITION, instruction="改个名字", timeout_seconds=10,
    )
    assert outcome.patch is None
    assert outcome.error is not None
    assert outcome.error.code is not None
    assert len(provider.calls) == 2


def test_unknown_reference_triggers_one_repair(monkeypatch) -> None:
    bad = patch_payload([
        {"op": "rename_node", "scope": "main", "node_id": "ghost", "name": "x"},
    ])
    good = patch_payload([
        {"op": "rename_node", "scope": "main", "node_id": "T1", "name": "x"},
    ])
    provider = FakeProvider([bad, good])
    monkeypatch.setattr("app.providers.workflow_patch.DeepSeekProvider",
                        lambda **kwargs: provider)
    engine = DefaultWorkflowPlanEngine(
        None, api_key="k" * 40,
        models={"deepseek-chat": ModelLimits(20000, 4096)},
        default_model="deepseek-chat",
    )
    outcome = engine.suggest_patch(
        definition=DEFINITION, instruction="改个名字", timeout_seconds=10,
    )
    assert outcome.patch is not None
    assert len(provider.calls) == 2
    # 修复消息里带上了引用错误
    repair = provider.calls[1][-1]["content"]
    assert "引用不存在的节点 ghost" in repair


def test_engine_without_key_returns_model_auth(monkeypatch) -> None:
    engine = DefaultWorkflowPlanEngine(None, api_key="")
    outcome = engine.suggest_patch(
        definition=DEFINITION, instruction="改个名字", timeout_seconds=10,
    )
    assert outcome.patch is None
    assert outcome.error is not None
    assert "DEEPSEEK_API_KEY" in outcome.error.message


def test_replace_and_expand_suggestions_are_validated(monkeypatch) -> None:
    bad = patch_payload([
        {"op": "replace_node", "scope": "main", "node_id": "T1", "node_type": "nope"},
        {"op": "expand_node", "scope": "main", "node_id": "T1",
         "module": {"module_id": "mod-x", "name": "重复模块", "nodes": [{"node_id": "x1", "type": "llm", "name": "x", "config": {"model_ref": "m", "prompt_template": "p"}, "inputs": [{"port": "in"}], "outputs": [{"port": "text"}]}], "edges": []}},
    ])
    good = patch_payload([
        {"op": "replace_node", "scope": "main", "node_id": "T1", "node_type": "agent",
         "config": {"agent_ref": "coder", "model_ref": "deepseek", "instruction": "实现"}},
    ])
    provider = FakeProvider([bad, good])
    monkeypatch.setattr("app.providers.workflow_patch.DeepSeekProvider",
                        lambda **kwargs: provider)
    engine = DefaultWorkflowPlanEngine(
        None, api_key="k" * 40,
        models={"deepseek-chat": ModelLimits(20000, 4096)},
        default_model="deepseek-chat",
    )
    outcome = engine.suggest_patch(
        definition=DEFINITION, instruction="把任务一换成 Agent", timeout_seconds=10,
    )
    assert outcome.patch is not None
    assert len(provider.calls) == 2
    # 未注册类型在契约解析层就被拒绝，修复消息里带 pydantic 的字段路径
    repair = provider.calls[1][-1]["content"]
    assert "replace_node.node_type" in repair


def test_suggestion_validator_flags_replace_and_expand() -> None:
    from app.providers.workflow_patch import _validate_suggestion
    from flowstudio_contracts.api import WorkflowPatch
    from flowstudio_contracts.workflow_nodes import WorkflowModule

    module_node = {"node_id": "x0", "type": "llm", "name": "x",
                   "config": {"model_ref": "m", "prompt_template": "p"},
                   "inputs": [{"port": "in"}], "outputs": [{"port": "text"}]}
    with_module = DEFINITION.model_copy(update={"modules": [
        WorkflowModule(module_id="mod-x", name="已有", nodes=[module_node], edges=[]),
    ]})
    errors = _validate_suggestion(with_module, WorkflowPatch.model_validate({
        "workflow_id": str(DEFINITION.workflow_id), "expected_revision": 1,
        "operations": [
            {"op": "replace_node", "scope": "main", "node_id": "ghost", "node_type": "agent"},
            {"op": "expand_node", "scope": "module:other", "node_id": "T1",
             "module": {"module_id": "mod-x", "name": "重复", "nodes": [{"node_id": "x1", "type": "llm", "name": "x", "config": {"model_ref": "m", "prompt_template": "p"}, "inputs": [{"port": "in"}], "outputs": [{"port": "text"}]}], "edges": []}},
            {"op": "expand_node", "scope": "main", "node_id": "T1",
             "module": {"module_id": "mod-x", "name": "重复", "nodes": [{"node_id": "x1", "type": "llm", "name": "x", "config": {"model_ref": "m", "prompt_template": "p"}, "inputs": [{"port": "in"}], "outputs": [{"port": "text"}]}], "edges": []}},
        ],
    }).operations)
    joined = "；".join(errors)
    assert "引用不存在的节点 ghost" in joined
    assert "未知作用域 module:other" in joined
    assert "模块 id mod-x 已存在" in joined


def test_suggestion_validator_flags_locked_nodes() -> None:
    from app.providers.workflow_patch import _validate_suggestion
    from flowstudio_contracts.api import WorkflowPatch

    locked = DEFINITION.model_copy(deep=True)
    locked.nodes[1].locked = True
    errors = _validate_suggestion(locked, WorkflowPatch.model_validate({
        "workflow_id": str(DEFINITION.workflow_id), "expected_revision": 1,
        "operations": [
            {"op": "rename_node", "scope": "main", "node_id": "T1", "name": "改名"},
        ],
    }).operations)
    assert errors and "已锁定" in errors[0]
