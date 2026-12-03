"""PlanningRun 协调器：领取 → 调用 PM 引擎 → 结构/图校验 → 终态写回。

模型调用永远在数据库事务外；状态迁移严格按
QUEUED → RUNNING → SUCCEEDED / NEEDS_INPUT / FAILED。
图校验调用 T05 编排器，不在本层重复实现算法。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy.orm import sessionmaker

from flowstudio_contracts import (
    AssumptionImpact,
    ModuleContract,
    PlanningConfig,
    PlanningMode,
    PlanningScope,
    PlanningStatus,
    RefineInfo,
    RunError,
    RunFailureCode,
    SpecRevision,
    TaskProposal,
    ValidationReport,
    check_module_links,
)
from flowstudio_contracts.codes import RETRYABLE_RUN_FAILURES
from flowstudio_contracts.constants import MAX_PLANNING_ATTEMPTS
from flowstudio_orchestration import build_plan
from flowstudio_pm.parser import ProposalError, with_blocking_questions
from flowstudio_pm.refine import RefineBase

from ..persistence import repos
from ..persistence.tables import PlanningRunRow
from ..providers.base import PlanningEngine, PlanningOutcome
from .module_merge import MergeOutcome, merge_refinement

LOGGER = logging.getLogger(__name__)


def _run_error(code: RunFailureCode, message: str) -> RunError:
    return RunError(code=code, message=message, retryable=code in RETRYABLE_RUN_FAILURES)


@dataclass
class _RefineDecision:
    """细化运行在合并与全局校验后的终态判断。"""

    status: PlanningStatus
    error: RunError | None = None
    report: ValidationReport | None = None
    proposal: TaskProposal | None = None
    modules: list[ModuleContract] | None = None
    refine: RefineInfo | None = None


class PlanningCoordinator:
    def __init__(self, sessionmaker_: sessionmaker, engine: PlanningEngine) -> None:
        self.sessionmaker = sessionmaker_
        self.engine = engine

    # ------------------------------------------------------------------ public
    def process(self, run_id: str) -> None:
        with self.sessionmaker() as session:
            row = session.get(PlanningRunRow, run_id)
            if row is None or row.status != PlanningStatus.QUEUED.value:
                return
            if not repos.mark_run_running(session, run_id):
                session.rollback()
                return
            session.commit()
            spec_revision_id = row.spec_revision_id
            mode = PlanningMode(row.mode)
            scope = PlanningScope(row.scope)
            config = PlanningConfig.model_validate_json(row.config_json)
            fixture_id = row.fixture_id
            base_payload = repos.planning_run_base(row)
            target_module_id = row.target_module_id
            target_task_id = row.target_task_id

        try:
            with self.sessionmaker() as session:
                spec_revision, _ = repos.get_spec_revision(session, spec_revision_id)
        except Exception:  # noqa: BLE001
            LOGGER.exception("读取规格版本失败：%s", spec_revision_id)
            failed = PlanningOutcome(
                error=_run_error(RunFailureCode.INTERNAL_ERROR, "读取规格版本失败")
            )
            self._finish(run_id, failed, PlanningStatus.FAILED, failed.error, None, None)
            return

        refine_base = None
        if scope.is_refine:
            if base_payload is None:
                missing = PlanningOutcome(
                    error=_run_error(RunFailureCode.INTERNAL_ERROR, "细化运行缺少草稿快照")
                )
                self._finish(run_id, missing, PlanningStatus.FAILED, missing.error, None)
                return
            refine_base = RefineBase.from_payload(
                base_payload, module_id=target_module_id, task_id=target_task_id
            )

        try:
            outcome = self.engine.plan(
                mode=mode,
                scope=scope,
                spec_revision=spec_revision,
                config=config,
                fixture_id=fixture_id,
                run_id=run_id,
                base=refine_base,
            )
        except Exception as exc:  # noqa: BLE001 - 任何引擎异常都必须落成显式失败
            LOGGER.exception("规划引擎异常：%s", run_id)
            outcome = PlanningOutcome(
                error=_run_error(RunFailureCode.INTERNAL_ERROR, f"规划引擎异常：{exc}")
            )

        if scope.is_refine:
            assert refine_base is not None  # 上面的缺失分支已返回
            decision = self._decide_refine(outcome, spec_revision, config, scope, refine_base)
            self._finish(
                run_id, outcome, decision.status, decision.error, decision.report,
                proposal=decision.proposal, modules=decision.modules, refine=decision.refine,
            )
            return

        status, error, report = self._decide(outcome, spec_revision, config, scope)
        self._finish(
            run_id, outcome, status, error, report,
            modules=outcome.modules if scope is PlanningScope.OUTLINE else None,
        )

    # ----------------------------------------------------------------- helpers
    def _decide(
        self,
        outcome: PlanningOutcome,
        spec_revision: SpecRevision,
        config: PlanningConfig,
        scope: PlanningScope,
    ) -> tuple[PlanningStatus, RunError | None, ValidationReport | None]:
        if len(outcome.attempts) > MAX_PLANNING_ATTEMPTS:
            return (
                PlanningStatus.FAILED,
                _run_error(
                    RunFailureCode.MODEL_BUDGET,
                    f"模型调用 {len(outcome.attempts)} 次超过上限 {MAX_PLANNING_ATTEMPTS}",
                ),
                None,
            )
        if outcome.error is not None:
            return PlanningStatus.FAILED, outcome.error, None

        proposal = outcome.proposal
        if proposal is None:
            return (
                PlanningStatus.FAILED,
                _run_error(RunFailureCode.MODEL_EMPTY, "模型返回空候选"),
                None,
            )

        if proposal.blocking_questions:
            return PlanningStatus.NEEDS_INPUT, None, None

        critical = [
            assumption
            for task in proposal.tasks
            for assumption in task.assumptions
            if assumption.impact is AssumptionImpact.CRITICAL
        ]
        if critical:
            return PlanningStatus.NEEDS_INPUT, None, None

        if scope is PlanningScope.OUTLINE:
            if not outcome.modules:
                return (
                    PlanningStatus.FAILED,
                    _run_error(RunFailureCode.MODEL_SCHEMA, "模型返回空模块草案"),
                    None,
                )
            problems = check_module_links(outcome.modules, proposal.tasks, require_all_tasks=True)
            if problems:
                return (
                    PlanningStatus.FAILED,
                    _run_error(RunFailureCode.MODEL_SCHEMA, "模块草案与任务不一致：" + "；".join(problems)),
                    None,
                )

        build = build_plan(proposal.tasks, spec_revision.content, config.policy)
        if not build.validation_report.valid:
            first = build.validation_report.errors[0] if build.validation_report.errors else None
            message = (
                f"{first.code}: {first.message}" if first is not None else "候选未通过结构与图校验"
            )
            return (
                PlanningStatus.FAILED,
                _run_error(RunFailureCode.MODEL_SCHEMA, message),
                build.validation_report,
            )
        return PlanningStatus.SUCCEEDED, None, build.validation_report

    def _decide_refine(
        self,
        outcome: PlanningOutcome,
        spec_revision: SpecRevision,
        config: PlanningConfig,
        scope: PlanningScope,
        base: RefineBase,
    ) -> _RefineDecision:
        """细化：先服务端合并，再对合并后的完整任务图做一次全局校验。"""
        if len(outcome.attempts) > MAX_PLANNING_ATTEMPTS:
            return _RefineDecision(
                PlanningStatus.FAILED,
                _run_error(
                    RunFailureCode.MODEL_BUDGET,
                    f"模型调用 {len(outcome.attempts)} 次超过上限 {MAX_PLANNING_ATTEMPTS}",
                ),
            )
        if outcome.error is not None:
            return _RefineDecision(PlanningStatus.FAILED, outcome.error)
        proposal = outcome.proposal
        if proposal is None:
            return _RefineDecision(
                PlanningStatus.FAILED,
                _run_error(RunFailureCode.MODEL_EMPTY, "模型返回空候选"),
            )
        if proposal.blocking_questions:
            return _RefineDecision(PlanningStatus.NEEDS_INPUT, proposal=proposal)

        merge = merge_refinement(
            scope=scope,
            modules=base.modules,
            tasks=base.tasks,
            refined=proposal.tasks,
            module_id=base.module_id,
            task_id=base.task_id,
            locked_task_ids=base.locked_task_ids,
        )
        if not merge.valid:
            return _RefineDecision(
                PlanningStatus.FAILED,
                _run_error(RunFailureCode.MODEL_SCHEMA, _merge_message(merge)),
            )

        try:
            merged = TaskProposal.model_validate(
                {"schema_version": "1.0", "tasks": merge.tasks, "blocking_questions": []},
                strict=True,
            )
        except Exception:  # noqa: BLE001 - 合并结果必须显式失败，不能落成半成品
            LOGGER.exception("细化合并结果不符合任务契约：%s", base.module_id or base.task_id)
            return _RefineDecision(
                PlanningStatus.FAILED,
                _run_error(RunFailureCode.MODEL_SCHEMA, "合并结果不符合任务契约"),
            )

        if merged.critical_assumption_ids:
            try:
                merged = with_blocking_questions(merged)
            except ProposalError as exc:
                return _RefineDecision(
                    PlanningStatus.FAILED,
                    _run_error(exc.code, str(exc)),
                )
            return _RefineDecision(PlanningStatus.NEEDS_INPUT, proposal=merged)

        build = build_plan(merged.tasks, spec_revision.content, config.policy)
        if not build.validation_report.valid:
            first = build.validation_report.errors[0] if build.validation_report.errors else None
            message = (
                f"{first.code}: {first.message}" if first is not None else "细化合并后未通过校验"
            )
            return _RefineDecision(
                PlanningStatus.FAILED,
                _run_error(RunFailureCode.MODEL_SCHEMA, message),
                report=build.validation_report,
                proposal=merged,
                modules=merge.modules,
            )
        return _RefineDecision(
            PlanningStatus.SUCCEEDED,
            report=build.validation_report,
            proposal=merged,
            modules=merge.modules,
            refine=RefineInfo(
                scope=scope,
                module_id=base.module_id,
                task_id=base.task_id,
                base_hash=base.base_hash,
                diff=merge.diff,
            ),
        )

    def _finish(
        self,
        run_id: str,
        outcome: PlanningOutcome,
        status: PlanningStatus | None,
        error: RunError | None,
        report: ValidationReport | None,
        *,
        proposal: TaskProposal | None = None,
        modules: list[ModuleContract] | None = None,
        refine: RefineInfo | None = None,
    ) -> None:
        status = status or PlanningStatus.FAILED
        final_proposal = proposal if proposal is not None else outcome.proposal
        with self.sessionmaker() as session:
            for attempt in outcome.attempts[:MAX_PLANNING_ATTEMPTS]:
                repos.add_attempt(
                    session,
                    run_id=run_id,
                    attempt_no=attempt.attempt_no,
                    request_hash=attempt.request_hash,
                    response=attempt.response,
                    usage=attempt.usage,
                    error=attempt.error,
                )
            repos.finish_run(
                session,
                run_id,
                status=status,
                proposal=final_proposal,
                modules=modules,
                report=report,
                error=error,
                usage=outcome.usage,
                attempt_count=len(outcome.attempts),
                refine=refine,
            )
            session.commit()


def _merge_message(merge: MergeOutcome) -> str:
    """把按模块分组的问题压成一条可读诊断；超出契约长度时截断。"""
    parts = []
    for module, problems in merge.issues_by_module.items():
        parts.append(f"{module}: " + "；".join(problems))
    message = "细化合并失败：" + "；".join(parts or merge.problems)
    return message[:1900]
