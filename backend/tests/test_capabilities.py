"""能力资源注册表接线：配置中的模型/工具/Agent/知识库只暴露稳定引用，不携带凭证。"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from app.config import Settings
from app.domain.capabilities import configured_capabilities
from app.domain.workflow_validation import validate_workflow
from flowstudio_contracts.workflow_nodes import (
    ControlEdge,
    EndConfig,
    EndNode,
    LLMConfig,
    LLMNode,
    Port,
    ResourceBinding,
    StartConfig,
    StartNode,
    WorkflowDefinition,
)


def settings(**overrides) -> Settings:
    base = Settings(
        data_dir=Path("."),
        database_url="sqlite://",
        default_model="deepseek-chat",
        model_allowlist=("configured-default", "deepseek-chat", "deepseek-reasoner"),
    )
    return base.with_overrides(**overrides)


def test_models_come_from_default_and_allowlist_without_configured_default() -> None:
    registry = configured_capabilities(settings())

    models = [entry.ref for entry in registry.list("model")]
    assert models == ["deepseek-chat", "deepseek-reasoner"]


def test_tool_and_agent_refs_come_from_settings_and_are_deduplicated() -> None:
    registry = configured_capabilities(settings(
        capability_tools=("fs", "fs", "shell"),
        capability_agents=("coder",),
    ))

    assert [entry.ref for entry in registry.list("tool")] == ["fs", "shell"]
    assert [entry.ref for entry in registry.list("agent")] == ["coder"]


def test_knowledge_refs_come_from_settings() -> None:
    registry = configured_capabilities(settings(capability_knowledge=("team-wiki", "team-wiki")))

    assert [entry.ref for entry in registry.list("knowledge")] == ["team-wiki"]
    assert registry.get("knowledge", "team-wiki").kind == "knowledge"


def test_registry_entries_carry_no_credentials() -> None:
    registry = configured_capabilities(settings(capability_tools=("fs",)))

    for entry in registry.list():
        assert not (set(entry.metadata) & {"api_key", "token", "secret", "password", "credential"})


def llm_workflow(model_ref: str) -> WorkflowDefinition:
    nodes = [
        StartNode(node_id="start", name="开始", config=StartConfig(), outputs=[Port(port="out")]),
        LLMNode(node_id="L1", name="总结", config=LLMConfig(model_ref=model_ref, prompt_template="总结 {{input}}"),
                inputs=[Port(port="in")], outputs=[Port(port="text")]),
        EndNode(node_id="end", name="结束", config=EndConfig(), inputs=[Port(port="in")]),
    ]
    edges = [
        ControlEdge(source_node_id="start", source_port="out", target_node_id="L1", target_port="in"),
        ControlEdge(source_node_id="L1", source_port="text", target_node_id="end", target_port="in"),
    ]
    return WorkflowDefinition(
        workflow_id=uuid4(),
        workflow_type="software_development",
        nodes=nodes,
        edges=edges,
        resource_bindings=[
            ResourceBinding(binding_id="r-1", node_id="L1", kind="model", ref=model_ref),
        ],
    )


def test_configured_model_binding_makes_workflow_execution_ready() -> None:
    registry = configured_capabilities(settings())
    report = validate_workflow(llm_workflow("deepseek-chat"), capabilities=registry, executor_available=True)

    assert report.valid, [item.code.value for item in report.errors]
    assert report.warnings == []
    assert report.readiness.execution_ready


def test_unknown_model_ref_is_rejected_when_models_are_configured() -> None:
    registry = configured_capabilities(settings())
    report = validate_workflow(llm_workflow("unknown-model"), capabilities=registry)

    assert "INVALID_RESOURCE_BINDING" in {item.code.value for item in report.errors}

