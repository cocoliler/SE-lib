"""草案引擎的分层生成与定点修复：逐层解析失败只重试一次，最终返回 MODEL_SCHEMA。"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from app.providers.workflow_plan import DefaultWorkflowPlanEngine
from flowstudio_contracts import RunFailureCode, SpecRevision
from flowstudio_contracts.spec import DesignSpecContent
from flowstudio_contracts.validation import Issue, IssueSeverity
from flowstudio_contracts.workflow_plan import WorkflowPlanDraft, WorkflowPlanMode
from flowstudio_pm.types import ModelLimits, ProviderResponse

SKELETON = {
    "title": "草案",
    "rationale": "按任务拆成三步",
    "nodes": [
        {"node_id": "start", "name": "开始"},
        {"node_id": "T1", "name": "写代码", "task_refs": ["T1"], "requirement_refs": ["R1"]},
        {"node_id": "end", "name": "结束"},
    ],
    "edges": [
        {"source_node_id": "start", "target_node_id": "T1"},
        {"source_node_id": "T1", "target_node_id": "end"},
    ],
}

TYPES = {
    "node_types": {"start": "start", "T1": "task", "end": "end"},
    "edges": [
        {"source_node_id": "start", "target_node_id": "T1"},
        {"source_node_id": "T1", "target_node_id": "end"},
    ],
}

CONFIGS = {"node_configs": {}, "declared_outputs": {"T1": ["doc"]}}


class FakeProvider:
    def __init__(self, contents: list[str]) -> None:
        self.contents = list(contents)
        self.calls: list[list[dict]] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args) -> bool:
        return False

    async def complete_json(self, *, messages, model, max_tokens, timeout_seconds):
        self.calls.append(list(messages))
        return ProviderResponse(content=self.contents.pop(0))


def spec_revision() -> SpecRevision:
    content = DesignSpecContent.model_validate(
        {
            "schema_version": "1.0",
            "product_name": "示例",
            "background": "中性背景",
            "goals": ["目标"],
            "target_users": ["用户"],
            "requirements": [
                {
                    "id": "R1",
                    "kind": "functional",
                    "text": "主要功能",
                    "priority": "must",
                    "acceptance_criteria": ["可观察"],
                }
            ],
            "technical_constraints": [],
            "development_constraints": [],
            "delivery_requirements": ["交付原型"],
            "acceptance_criteria": ["关键路径可用"],
            "supplemental_text": "",
            "confirmed_assumptions": [],
        }
    )
    return SimpleNamespace(content=content)  # type: ignore[return-value]


def engine_with(provider: FakeProvider) -> DefaultWorkflowPlanEngine:
    engine = DefaultWorkflowPlanEngine(
        None,
        api_key="k" * 40,
        models={"deepseek-chat": ModelLimits(20000, 4096)},
        default_model="deepseek-chat",
    )
    return engine


def layered_contents() -> list[str]:
    return [json.dumps(SKELETON), json.dumps(TYPES), json.dumps(CONFIGS)]


def test_layers_are_called_in_order_and_assembled(monkeypatch) -> None:
    provider = FakeProvider(layered_contents())
    monkeypatch.setattr("app.providers.workflow_plan.DeepSeekProvider", lambda **kwargs: provider)

    outcome = asyncio.run(
        engine_with(provider)._real(
            spec_revision=spec_revision(), tasks=[], instruction="", timeout_seconds=10,
            max_inline_tasks=8, max_module_tasks=12,
        )
    )

    assert outcome.error is None
    assert outcome.draft is not None
    # 骨架 → 类型 → 配置：三次调用。
    assert len(provider.calls) == 3
    assert "骨架" in provider.calls[0][0]["content"]
    assert "节点类型" in provider.calls[1][0]["content"]
    assert "配置" in provider.calls[2][0]["content"]
    # 装配后节点带类型与需求引用。
    node = next(item for item in outcome.draft.nodes if item.node_id == "T1")
    assert node.node_type == "task"
    assert node.requirement_refs == ["R1"]
    assert outcome.draft.declared_outputs == {"T1": ["doc"]}
    assert len(outcome.draft.edges) == 2


def test_layer_parse_failure_retries_once_then_succeeds(monkeypatch) -> None:
    provider = FakeProvider(["not json", json.dumps(SKELETON), json.dumps(TYPES), json.dumps(CONFIGS)])
    monkeypatch.setattr("app.providers.workflow_plan.DeepSeekProvider", lambda **kwargs: provider)

    outcome = asyncio.run(
        engine_with(provider)._real(
            spec_revision=spec_revision(), tasks=[], instruction="", timeout_seconds=10,
            max_inline_tasks=8, max_module_tasks=12,
        )
    )

    assert outcome.error is None
    assert outcome.draft is not None
    # 骨架层失败重试一次，之后进入类型层与配置层。
    assert len(provider.calls) == 4
    assert len(provider.calls[1]) == 3


def test_layer_parse_failure_stops_after_one_retry(monkeypatch) -> None:
    provider = FakeProvider(["not json", "still not json"])
    monkeypatch.setattr("app.providers.workflow_plan.DeepSeekProvider", lambda **kwargs: provider)

    outcome = asyncio.run(
        engine_with(provider)._real(
            spec_revision=spec_revision(), tasks=[], instruction="", timeout_seconds=10,
            max_inline_tasks=8, max_module_tasks=12,
        )
    )

    assert outcome.draft is None
    assert outcome.error is not None
    assert outcome.error.code is RunFailureCode.MODEL_SCHEMA
    assert len(provider.calls) == 2


def test_modify_passes_previous_draft_and_feedback(monkeypatch) -> None:
    provider = FakeProvider(layered_contents())
    monkeypatch.setattr("app.providers.workflow_plan.DeepSeekProvider", lambda **kwargs: provider)
    previous = WorkflowPlanDraft.model_validate({
        "title": "上一版",
        "nodes": [{"node_id": "start", "node_type": "start", "name": "开始"}],
    })

    outcome = asyncio.run(
        engine_with(provider)._real(
            spec_revision=spec_revision(), tasks=[], instruction="", timeout_seconds=10,
            max_inline_tasks=8, max_module_tasks=12,
            previous_draft=previous, feedback="把结束节点改名为交付",
        )
    )

    assert outcome.error is None
    payload = json.loads(provider.calls[0][1]["content"])
    assert payload["feedback"] == "把结束节点改名为交付"
    assert payload["previous_draft"]["title"] == "上一版"


def test_repair_only_changes_named_nodes(monkeypatch) -> None:
    provider = FakeProvider([json.dumps({
        "nodes": [{"node_id": "T1", "name": "写代码"}],
        "node_configs": {"T1": {"description": "改好了", "assigned_role": "developer",
                                "priority": "medium", "deliverables": [{"id": "doc", "text": "产出"}],
                                "acceptance_criteria": ["可验收"]}},
    })])
    monkeypatch.setattr("app.providers.workflow_plan.DeepSeekProvider", lambda **kwargs: provider)
    draft = WorkflowPlanDraft.model_validate({
        "title": "草案",
        "nodes": [
            {"node_id": "start", "node_type": "start", "name": "开始"},
            {"node_id": "T1", "node_type": "task", "name": "写代码", "task_refs": ["T1"]},
            {"node_id": "end", "node_type": "end", "name": "结束"},
        ],
        "edges": [{"source_node_id": "start", "target_node_id": "T1"},
                  {"source_node_id": "T1", "target_node_id": "end"}],
    })
    issues = [Issue(code="INVALID_NODE_CONFIG", severity=IssueSeverity.ERROR, path="/nodes/1/config",
                    message="缺少必需配置：description", task_ids=["T1"], edges=[], suggestion="补齐配置")]

    outcome = engine_with(provider).repair(
        draft=draft, issues=issues, spec_revision=spec_revision(), tasks=[], timeout_seconds=10,
    )

    assert outcome.error is None
    assert outcome.draft is not None
    fixed = next(item for item in outcome.draft.nodes if item.node_id == "T1")
    assert fixed.config is not None
    assert fixed.config["description"] == "改好了"
    # 未点名的节点原样保留。
    assert next(item for item in outcome.draft.nodes if item.node_id == "start").name == "开始"
    # 缺陷只交给模型一次。
    assert len(provider.calls) == 1
    defects = json.loads(provider.calls[0][1]["content"])["defects"]
    assert defects[0]["node_ids"] == ["T1"]
