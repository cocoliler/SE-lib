"""解析服务端允许的模型与有效请求额度。"""

from __future__ import annotations

import json
import os

from flowstudio_contracts.constants import MAX_OUTPUT_TOKENS
from flowstudio_pm.types import ModelLimits

from ..config import Settings
from ..errors import validation_failed


def resolve_model(settings: Settings, model: str) -> str:
    if model == "configured-default":
        return settings.default_model
    if model not in settings.model_allowlist and model != settings.default_model:
        raise validation_failed(f"模型不在服务端 allowlist 中：{model}")
    return model


def configured_limits(models: tuple[str, ...]) -> dict[str, ModelLimits]:
    """以保守应用配置初始化模型能力，具体部署可按模型覆盖。"""
    raw = json.loads(os.getenv("FLOWSTUDIO_MODEL_LIMITS_JSON") or "{}")
    if not isinstance(raw, dict):
        raise ValueError("FLOWSTUDIO_MODEL_LIMITS_JSON 必须是按模型名索引的 JSON 对象")
    limits = {}
    for model in models:
        if model == "configured-default":
            continue
        fields = raw.get(model, {"context_tokens": 32_768, "max_output_tokens": MAX_OUTPUT_TOKENS})
        if not isinstance(fields, dict) or set(fields) != {"context_tokens", "max_output_tokens"}:
            raise ValueError(f"模型 {model} 缺少合法的上下文与输出限额配置")
        limits[model] = ModelLimits(fields["context_tokens"], fields["max_output_tokens"])
    return limits
