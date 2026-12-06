"""规划引擎端口。

PM 的职责边界：理解规格、提出任务；不决定合法性（由 T05 纯函数编排器决定），不执行工具。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from collections.abc import Sequence

from flowstudio_contracts import (
    PlanningConfig,
    PlanningMode,
    RunError,
    SpecRevision,
    TaskProposal,
    TokenUsage,
)
from flowstudio_contracts.tasks import Task
from flowstudio_contracts.validation import Issue
from flowstudio_contracts.workflow_nodes import WorkflowDefinition
from flowstudio_contracts.workflow_plan import WorkflowPlanDraft, WorkflowPlanMode
from flowstudio_contracts.api import WorkflowPatch


@dataclass
class AttemptRecord:
    attempt_no: int
    request_hash: str
    response: dict | None = None
    usage: dict | None = None
    error: dict | None = None


@dataclass
class PlanningOutcome:
    proposal: TaskProposal | None = None
    error: RunError | None = None
    usage: TokenUsage | None = None
    attempts: list[AttemptRecord] = field(default_factory=list)


class PlanningEngine(Protocol):
    def fixtures(self) -> tuple[str, ...]:
        """可用 TEST fixture 的 ID 列表。"""

    def plan(
        self,
        *,
        mode: PlanningMode,
        spec_revision: SpecRevision,
        config: PlanningConfig,
        fixture_id: str | None,
        run_id: str,
    ) -> PlanningOutcome:
        """执行一次规划（可能包含内部有界修复）。同步调用，不持有数据库事务。"""


@dataclass
class WorkflowPlanOutcome:
    """一次草案生成的結果；失败时只返回错误，不伪造草案。"""

    draft: WorkflowPlanDraft | None = None
    error: RunError | None = None


@dataclass
class WorkflowPatchSuggestionOutcome:
    """一次补丁建议的结果；失败时只返回错误，不伪造操作序列。"""

    patch: WorkflowPatch | None = None
    error: RunError | None = None


class WorkflowPlanEngine(Protocol):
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
        """按模式生成草案；TEST 读 fixture，REAL 调模型，不在这里落库。

        `previous_draft` + `feedback` 是 modify：只有 REAL 能兑现反馈。
        """

    def suggest_patch(
        self,
        *,
        definition: WorkflowDefinition,
        instruction: str,
        timeout_seconds: float,
    ) -> WorkflowPatchSuggestionOutcome:
        """按自然语言反馈产出操作序列；最多内部修复一次，不在这里落库。

        返回的补丁只含 operations/rationale，`workflow_id` 与 `expected_revision`
        由服务端填充；引用不存在的 ID/端口视为模型输出无效。
        """

    def repair(
        self,
        *,
        draft: WorkflowPlanDraft,
        issues: Sequence[Issue],
        spec_revision: SpecRevision,
        tasks: Sequence[Task],
        timeout_seconds: float,
    ) -> WorkflowPlanOutcome:
        """定点修复：按校验缺陷只改出问题的节点与边，返回修好的草案。

        展开后校验不通过时调用一次；模型只看到被点名的节点与边，
        其余部分保持原样，避免整张图被重新设计。
        """
