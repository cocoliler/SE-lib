"""能力资源注册表接线：把配置里的模型/工具/Agent 转成只含稳定引用的注册表。

节点类型注册（`NODE_SPECS`）回答"有哪些节点"；这里回答"当前环境能挂哪些能力"。
两者都通过 `GET /node-registry` 下发给前端与规划器，凭证不进入工作流 JSON。
"""

from __future__ import annotations

from flowstudio_contracts.node_registry import CapabilityRef, CapabilityRegistry

from ..config import Settings, load_settings

# `configured-default` 是"使用默认模型"的占位符，不是可挂载的资源引用。
_MODEL_SENTINELS = frozenset({"configured-default"})


def _models(settings: Settings) -> list[str]:
    ordered: list[str] = []
    for value in (settings.default_model, *settings.model_allowlist):
        if value and value not in _MODEL_SENTINELS and value not in ordered:
            ordered.append(value)
    return ordered


def configured_capabilities(settings: Settings | None = None) -> CapabilityRegistry:
    """按运行配置构造能力注册表；同一引用只登记一次，label 只放非敏感文本。"""

    settings = settings or load_settings()
    entries: list[CapabilityRef] = []
    for ref in _models(settings):
        entries.append(CapabilityRef(ref=ref, kind="model", label=ref))
    for kind, values in (
        ("tool", settings.capability_tools),
        ("agent", settings.capability_agents),
        ("knowledge", settings.capability_knowledge),
    ):
        seen: set[str] = set()
        for ref in values:
            if not ref or ref in seen:
                continue
            seen.add(ref)
            entries.append(CapabilityRef(ref=ref, kind=kind, label=ref))
    return CapabilityRegistry(entries)


__all__ = ["configured_capabilities"]
