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
    Task,
    TaskPriority,
    TaskProposal,
    check_outline_shape,
    sha256_hex,
)
from flowstudio_contracts.codes import RETRYABLE_RUN_FAILURES
from flowstudio_pm.parser import ProposalError, with_blocking_questions
from flowstudio_pm.refine import RefineBase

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


def _unique_task_id(candidate: str, known: set[str]) -> str:
    if candidate not in known:
        return candidate
    index = 2
    while f"{candidate}-{index}" in known:
        index += 1
    return f"{candidate}-{index}"


def synthetic_refinement(
    *, base: RefineBase, scope: PlanningScope
) -> tuple[list[Task], str]:
    """TEST 场合同步拆分目标产出，生成必然可合并的细化子树。

    fixture 只作为“可用样例”的门槛；具体任务由草稿确定，避免样例与提交草稿
    的 id/交付物对不上。返回任务列表与人读范围说明。
    """
    locked = set(base.locked_task_ids)
    if scope is PlanningScope.MODULE_REFINE:
        module = base.target_module
        if module is None:
            raise ProposalError(RunFailureCode.MODEL_SCHEMA, "细化缺少目标模块", "/module_id")
        replaced = [
            task for task in base.tasks if task.module_id == module.module_id and task.task_id not in locked
        ]
        template = replaced[0] if replaced else next(
            (task for task in base.tasks if task.module_id == module.module_id), None
        )
        replaced_ids = {task.task_id for task in replaced}
        outputs = module.outputs
        scope_label = f"模块 {module.module_id}"
    else:
        target = base.target_task
        if target is None:
            raise ProposalError(RunFailureCode.MODEL_SCHEMA, "细化缺少目标任务", "/task_id")
        template = target
        replaced_ids = {target.task_id}
        outputs = target.deliverables
        scope_label = f"任务 {target.task_id}"

    known = {task.task_id for task in base.tasks}
    template_dependencies = [
        item for item in (template.dependencies if template is not None else []) if item not in replaced_ids
    ]
    tasks: list[Task] = []
    previous: str | None = None
    for index, output in enumerate(outputs, start=1):
        prefix = f"R-{scope_label.split()[-1]}-{index}"
        task_id = _unique_task_id(prefix, known)
        known.add(task_id)
        tasks.append(
            Task(
                task_id=task_id,
                module_id=template.module_id if template is not None else (
                    base.target_module.module_id if base.target_module is not None else None
                ),
                name=output.text[:60],
                description=f"细化自 {scope_label}，只负责交付 {output.id}，其余部分由同模块其他任务承担。",
                category=template.category if template is not None else "design",
                stage=template.stage if template is not None else "design",
                priority=template.priority if template is not None else TaskPriority.MEDIUM,
                assigned_role=template.assigned_role if template is not None else "developer",
                dependencies=[previous] if previous is not None else template_dependencies,
                inputs=[],
                deliverables=[output],
                acceptance_criteria=[f"{output.text} 可被下游直接使用"],
                source_requirement_ids=(
                    module.requirement_ids if scope is PlanningScope.MODULE_REFINE
                    else (template.source_requirement_ids if template is not None else [])
                ),
                rationale="TEST fixture 按产出拆分，验证合并与 diff 流程。",
                assumptions=[],
                estimated_effort=None,
            )
        )
        previous = task_id
    return tasks, scope_label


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
        base: RefineBase | None = None,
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
                "base_hash": base.base_hash if base is not None else None,
            }
        )

        if scope.is_refine:
            if base is None:
                return self._failed(
                    request_hash, RunFailureCode.MODEL_SCHEMA, "细化运行缺少草稿基底"
                )
            try:
                tasks, _ = synthetic_refinement(base=base, scope=scope)
                proposal = TaskProposal.model_validate(
                    {"schema_version": "1.0", "tasks": tasks, "blocking_questions": []},
                    strict=True,
                )
            except ProposalError as exc:
                return self._failed(request_hash, exc.code, str(exc))
            response = proposal.model_dump(mode="json", by_alias=True)
            return PlanningOutcome(
                proposal=proposal,
                attempts=[
                    AttemptRecord(
                        attempt_no=1,
                        request_hash=request_hash,
                        response=response,
                        usage={"total_tokens": 0},
                        error=None,
                    )
                ],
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
