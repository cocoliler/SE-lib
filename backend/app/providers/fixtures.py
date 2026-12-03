"""TEST fixture Provider：从 fixtures 目录读取 TaskProposal 或模块草案 JSON。

这是 C（PM Agent）落地前的可运行占位：TEST 必须是用户明确选择的 fixture，
未知 fixture 在 API 层直接 422，不会静默伪造结果。
"""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import ValidationError

from flowstudio_contracts import (
    ModuleContract,
    ModuleOutlinePayload,
    PlanningConfig,
    PlanningMode,
    PlanningScope,
    RunError,
    RunFailureCode,
    SpecRevision,
    TaskProposal,
    check_outline_shape,
    sha256_hex,
)
from flowstudio_contracts.codes import RETRYABLE_RUN_FAILURES
from flowstudio_pm.parser import ProposalError, with_blocking_questions

from .base import AttemptRecord, PlanningOutcome


class FixtureNotFound(Exception):
    pass


def normalize_fixture_proposal(proposal: TaskProposal) -> tuple[TaskProposal | None, RunError | None]:
    """TEST 与 REAL 复用同一关键假设问句规则；达到契约容量时返回可读取的失败。"""
    if not proposal.critical_assumption_ids:
        return proposal, None
    try:
        return with_blocking_questions(proposal), None
    except ProposalError as exc:
        return None, RunError(code=exc.code, message=str(exc), retryable=exc.code in RETRYABLE_RUN_FAILURES)


def _outline_proposal(payload: ModuleOutlinePayload) -> TaskProposal:
    return TaskProposal.model_validate(
        {
            "schema_version": payload.schema_version,
            "tasks": payload.tasks,
            "blocking_questions": payload.blocking_questions,
        }
    )


class FixtureEngine:
    def __init__(self, fixtures_dir: Path | None) -> None:
        self.fixtures_dir = Path(fixtures_dir) if fixtures_dir else None

    def fixtures(self) -> tuple[str, ...]:
        if self.fixtures_dir is None or not self.fixtures_dir.is_dir():
            return ()
        return tuple(sorted(path.stem for path in self.fixtures_dir.glob("*.json")))

    def plan(
        self,
        *,
        mode: PlanningMode,
        scope: PlanningScope,
        spec_revision: SpecRevision,
        config: PlanningConfig,
        fixture_id: str | None,
        run_id: str,
    ) -> PlanningOutcome:
        if fixture_id is None:
            raise FixtureNotFound("TEST 模式必须提供 fixture_id")
        path = (self.fixtures_dir / f"{fixture_id}.json") if self.fixtures_dir else None
        if path is None or not path.is_file():
            raise FixtureNotFound(f"未知 fixture：{fixture_id}")
        raw = json.loads(path.read_text(encoding="utf-8"))
        request_hash = sha256_hex(
            {
                "run_id": run_id,
                "fixture_id": fixture_id,
                "scope": scope.value,
                "spec_revision_id": str(spec_revision.id),
                "config": config.model_dump(mode="json", by_alias=True),
            }
        )

        modules: list[ModuleContract] | None = None
        try:
            if scope is PlanningScope.OUTLINE:
                outline = ModuleOutlinePayload.model_validate(raw)
                proposal = _outline_proposal(outline)
                modules = list(outline.modules)
            else:
                proposal = TaskProposal.model_validate(raw)
        except ValidationError:
            return self._failed(
                request_hash, RunFailureCode.MODEL_SCHEMA, f"fixture {fixture_id} 与 {scope.value} 作用域不匹配"
            )

        candidate, error = normalize_fixture_proposal(proposal)
        if error is None and candidate is not None and scope is PlanningScope.OUTLINE and not candidate.is_blocked:
            if not modules:
                error = RunError(
                    code=RunFailureCode.MODEL_SCHEMA, message="模块草案至少需要一个模块", retryable=False
                )
                candidate = None
            else:
                problems = check_outline_shape(modules, candidate.tasks)
                if problems:
                    error = RunError(
                        code=RunFailureCode.MODEL_SCHEMA,
                        message="模块草案不一致：" + "；".join(problems),
                        retryable=False,
                    )
                    candidate = None
        return PlanningOutcome(
            proposal=candidate,
            modules=modules,
            error=error,
            attempts=[
                AttemptRecord(
                    attempt_no=1,
                    request_hash=request_hash,
                    response=raw,
                    usage={"total_tokens": 0},
                    error={"code": error.code.value} if error else None,
                )
            ],
        )

    @staticmethod
    def _failed(request_hash: str, code: RunFailureCode, message: str) -> PlanningOutcome:
        error = RunError(code=code, message=message, retryable=code in RETRYABLE_RUN_FAILURES)
        return PlanningOutcome(
            error=error,
            attempts=[
                AttemptRecord(
                    attempt_no=1,
                    request_hash=request_hash,
                    usage={"total_tokens": 0},
                    error={"code": error.code.value},
                )
            ],
        )
