"""工作流草案引擎：TEST fixture 与真实模型两条路径。

与 PM Agent 的边界一致：模型只产出骨架；本模块只做"调用 + 解析 + 最多一次修复"。
结构是否合法由 `workflow_plan_service` 的展开与 `validate_workflow` 决定，引擎不判。

真实模型走分层生成（讨论记录 7.3）：骨架 → 类型 → 配置，逐层解析、逐层最多修复一次；
草案展开后校验不通过时，可再走一次定点修复，只改出问题的节点与边。

失败一律返回 `RunError`，由服务层映射成 HTTP `MODEL_FAILED`；没有密钥时返回
`MODEL_AUTH`，不伪造草案。
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path

from flowstudio_contracts import RunError, RunFailureCode, SpecRevision, Task
from flowstudio_contracts.constants import MAX_OUTPUT_TOKENS, PLANNING_REQUEST_TIMEOUT_SECONDS
from flowstudio_contracts.validation import Issue
from flowstudio_contracts.workflow_plan import WorkflowPlanDraft, WorkflowPlanMode
from flowstudio_pm.providers.deepseek import DeepSeekProvider
from flowstudio_pm.types import ModelLimits, ProviderFailure, ProviderFailureKind
from flowstudio_pm.workflow_plan_layers import (
    ConfigDraft,
    RepairDraft,
    SkeletonDraft,
    TypeDraft,
    assemble_draft,
    build_config_messages,
    build_repair_messages,
    build_skeleton_messages,
    build_type_messages,
    merge_repairs,
)
from flowstudio_pm.workflow_plan_prompt import repair_message

from .base import WorkflowPlanOutcome
from .workflow_patch import _FAILURE_CODES, _FENCE, _strip_fences, WorkflowPatchEngineMixin


class _ProviderStopped(Exception):
    """模型调用层失败（鉴权、限流、网络等）：直接映射成运行错误。"""

    def __init__(self, code: RunFailureCode, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _parse_layer(content: str, model: type):  # noqa: ANN001 - pydantic 模型类
    payload = json.loads(_strip_fences(content))
    if not isinstance(payload, dict):
        raise ValueError("模型输出必须是 JSON 对象")
    return model.model_validate(payload)


class DefaultWorkflowPlanEngine(WorkflowPatchEngineMixin):
    """默认引擎；`fixtures_dir` 下的 `workflow-plans/` 存放 TEST 草案，补丁建议见 mixin。"""

    def __init__(
        self,
        fixtures_dir: Path | None,
        *,
        api_key: str = "",
        models: Mapping[str, ModelLimits] | None = None,
        default_model: str = "deepseek-chat",
    ) -> None:
        self._fixtures_dir = Path(fixtures_dir) if fixtures_dir else None
        self._api_key = api_key
        self._models = dict(models or {})
        self._default_model = default_model

    def fixtures(self) -> tuple[str, ...]:
        root = self._fixtures_dir / "workflow-plans" if self._fixtures_dir else None
        if root is None or not root.is_dir():
            return ()
        return tuple(sorted(path.stem for path in root.glob("*.json")))

    def plan(
        self,
        *,
        mode: WorkflowPlanMode,
        spec_revision: SpecRevision,
        tasks: list[Task],
        instruction: str,
        fixture_id: str | None,
        timeout_seconds: float,
        max_inline_tasks: int = 8,
        max_module_tasks: int = 12,
        previous_draft: WorkflowPlanDraft | None = None,
        feedback: str = "",
    ) -> WorkflowPlanOutcome:
        if mode is WorkflowPlanMode.TEST:
            return self._fixture(fixture_id)
        if mode is WorkflowPlanMode.REAL:
            return asyncio.run(
                self._real(
                    spec_revision=spec_revision,
                    tasks=tasks,
                    instruction=instruction,
                    timeout_seconds=timeout_seconds,
                    max_inline_tasks=max_inline_tasks,
                    max_module_tasks=max_module_tasks,
                    previous_draft=previous_draft,
                    feedback=feedback,
                )
            )
        return WorkflowPlanOutcome(
            error=RunError(code=RunFailureCode.INTERNAL_ERROR, message="不支持的生成模式", retryable=False)
        )

    def _fixture(self, fixture_id: str | None) -> WorkflowPlanOutcome:
        if self._fixtures_dir is None or fixture_id is None:
            return WorkflowPlanOutcome(
                error=RunError(
                    code=RunFailureCode.MODEL_SCHEMA,
                    message="TEST 模式必须提供 fixture_id，且需配置 fixtures 目录",
                    retryable=False,
                )
            )
        path = self._fixtures_dir / "workflow-plans" / f"{fixture_id}.json"
        if not path.is_file():
            return WorkflowPlanOutcome(
                error=RunError(
                    code=RunFailureCode.MODEL_SCHEMA,
                    message=f"未知的测试草案 {fixture_id}",
                    retryable=False,
                )
            )
        try:
            return WorkflowPlanOutcome(draft=WorkflowPlanDraft.model_validate(json.loads(path.read_text(encoding="utf-8"))))
        except (OSError, ValueError) as exc:
            return WorkflowPlanOutcome(
                error=RunError(code=RunFailureCode.MODEL_SCHEMA, message=f"草案 fixture 无效：{exc}", retryable=False)
            )

    async def _ask(self, provider, messages, model, bounded):  # noqa: ANN001 - provider 与分层模型
        """调用模型解析一层结果；解析失败按层最多修复一次。"""

        last_error = "模型输出不符合分层契约"
        current = list(messages)
        for attempt in range(2):
            try:
                response = await provider.complete_json(
                    messages=current,
                    model=self._default_model,
                    max_tokens=MAX_OUTPUT_TOKENS,
                    timeout_seconds=bounded,
                )
            except ProviderFailure as failure:
                raise _ProviderStopped(_FAILURE_CODES[failure.kind], str(failure)) from failure
            content = response.content or ""
            try:
                return _parse_layer(content, model)
            except (ValueError, TypeError) as exc:
                last_error = str(exc)
                if attempt == 0:
                    current = [*current, repair_message(last_error)]
        raise ValueError(last_error)

    async def _real(
        self,
        *,
        spec_revision: SpecRevision,
        tasks: list[Task],
        instruction: str,
        timeout_seconds: float,
        max_inline_tasks: int,
        max_module_tasks: int,
        previous_draft: WorkflowPlanDraft | None = None,
        feedback: str = "",
    ) -> WorkflowPlanOutcome:
        if not self._api_key:
            return WorkflowPlanOutcome(
                error=RunError(
                    code=RunFailureCode.MODEL_AUTH,
                    message="后端未配置 DEEPSEEK_API_KEY，无法生成草案。",
                    retryable=False,
                )
            )
        try:
            provider = DeepSeekProvider(api_key=self._api_key, allowed_models=self._models)
        except ValueError as exc:
            return WorkflowPlanOutcome(
                error=RunError(code=RunFailureCode.MODEL_AUTH, message=str(exc), retryable=False)
            )

        bounded = min(timeout_seconds, PLANNING_REQUEST_TIMEOUT_SECONDS)
        try:
            async with provider:
                # 分层生成：骨架 → 类型 → 配置，逐层解析、逐层最多修复一次。
                skeleton = await self._ask(
                    provider,
                    build_skeleton_messages(
                        spec_revision, tasks, instruction,
                        max_inline_tasks=max_inline_tasks, max_module_tasks=max_module_tasks,
                        previous_draft=previous_draft.model_dump(mode="json") if previous_draft else None,
                        feedback=feedback,
                    ),
                    SkeletonDraft,
                    bounded,
                )
                types = await self._ask(
                    provider,
                    build_type_messages(spec_revision, tasks, skeleton),
                    TypeDraft,
                    bounded,
                )
                configs = await self._ask(
                    provider,
                    build_config_messages(spec_revision, tasks, skeleton, types),
                    ConfigDraft,
                    bounded,
                )
                return WorkflowPlanOutcome(draft=assemble_draft(skeleton, types, configs))
        except _ProviderStopped as stop:
            return WorkflowPlanOutcome(
                error=RunError(code=stop.code, message=stop.message, retryable=False)
            )
        except (ValueError, TypeError) as exc:
            return WorkflowPlanOutcome(
                error=RunError(code=RunFailureCode.MODEL_SCHEMA, message=str(exc), retryable=False)
            )

    def repair(
        self,
        *,
        draft: WorkflowPlanDraft,
        issues: Sequence[Issue],
        spec_revision: SpecRevision,
        tasks: Sequence[Task],
        timeout_seconds: float,
    ) -> WorkflowPlanOutcome:
        """定点修复：只把校验器点名的节点与边交给模型，其余保持原样。"""

        if not self._api_key:
            return WorkflowPlanOutcome(
                error=RunError(
                    code=RunFailureCode.MODEL_AUTH,
                    message="后端未配置 DEEPSEEK_API_KEY，无法定点修复。",
                    retryable=False,
                )
            )
        try:
            provider = DeepSeekProvider(api_key=self._api_key, allowed_models=self._models)
        except ValueError as exc:
            return WorkflowPlanOutcome(
                error=RunError(code=RunFailureCode.MODEL_AUTH, message=str(exc), retryable=False)
            )
        defects = [
            {
                "code": item.code.value,
                "path": item.path,
                "message": item.message,
                "node_ids": list(item.task_ids),
            }
            for item in issues
        ]
        bounded = min(timeout_seconds, PLANNING_REQUEST_TIMEOUT_SECONDS)
        try:
            return asyncio.run(self._repair(
                provider=provider,
                draft=draft,
                defects=defects,
                spec_revision=spec_revision,
                tasks=tasks,
                bounded=bounded,
            ))
        except _ProviderStopped as stop:
            return WorkflowPlanOutcome(
                error=RunError(code=stop.code, message=stop.message, retryable=False)
            )
        except (ValueError, TypeError) as exc:
            return WorkflowPlanOutcome(
                error=RunError(code=RunFailureCode.MODEL_SCHEMA, message=str(exc), retryable=False)
            )

    async def _repair(
        self,
        *,
        provider,
        draft: WorkflowPlanDraft,
        defects: list[dict],
        spec_revision: SpecRevision,
        tasks: Sequence[Task],
        bounded: float,
    ) -> WorkflowPlanOutcome:
        async with provider:
            repairs = await self._ask(
                provider,
                build_repair_messages(spec_revision, tasks, draft, defects),
                RepairDraft,
                bounded,
            )
            return WorkflowPlanOutcome(draft=merge_repairs(draft, repairs))


__all__ = ["DefaultWorkflowPlanEngine"]
