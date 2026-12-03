"""按冻结的计划版本预览和保存单任务细化结果。"""

from __future__ import annotations

import asyncio
import os

from sqlalchemy.orm import Session

from flowstudio_contracts import AssumptionImpact, IssueCode, PlanRevision, PlanningConfig, PlanningMode, SpecRevision, Task
from flowstudio_contracts.api import SavePlanRevisionRequest
from flowstudio_contracts.patches import ApplyTaskPatchRequest, TaskPatch, TaskPatchOperation, TaskPatchPreview, TaskPatchPreviewRequest
from flowstudio_orchestration import build_plan
from flowstudio_pm.budget import BudgetError
from flowstudio_pm.providers.deepseek import DeepSeekProvider
from flowstudio_pm.task_patch import RefinementError, generate_refinement
from flowstudio_pm.types import ProviderFailure

from ..config import Settings
from ..errors import make_issue, revision_conflict, validation_failed
from ..persistence import repos
from ..providers.model_config import configured_limits, resolve_model
from . import plan_service


def _current_base(session: Session, revision_id: str, base_hash: str) -> PlanRevision:
    revision = plan_service.get_revision_or_404(session, revision_id)
    plan = repos.get_plan_row(session, str(revision.plan_id))
    if plan.latest_revision != revision.revision or revision.hash != base_hash:
        raise revision_conflict(plan.latest_revision, "计划版本或内容已变化，请读取最新版后重新预览")
    return revision


def _target(base: PlanRevision, task_id: str) -> Task:
    for task in base.tasks:
        if task.task_id == task_id:
            return task
    raise validation_failed("目标任务不属于此计划版本")


def _in_scope_tasks(base: PlanRevision, patch: TaskPatch) -> list[Task]:
    """保持原任务 ID 和边界依赖，允许加入与目标相连的子任务。"""
    target = _target(base, patch.target_task_id)
    existing_ids = {task.task_id for task in base.tasks}
    added: list[Task] = []
    replacement = target
    seen: set[str] = set()
    for operation in patch.operations:
        task = operation.task
        if task.task_id in seen:
            raise validation_failed("一个任务只能有一项补丁操作")
        seen.add(task.task_id)
        if operation.op == "replace":
            if task.task_id != target.task_id:
                raise validation_failed("补丁只能替换指定任务")
            replacement = task
        else:
            if task.task_id in existing_ids:
                raise validation_failed("新增任务 ID 已占用")
            added.append(task)

    local_ids = {target.task_id, *(task.task_id for task in added)}
    allowed_dependencies = local_ids | set(target.dependencies)
    tasks = [replacement, *added]
    if not set(target.dependencies).issubset(replacement.dependencies):
        raise validation_failed("补丁必须保留目标任务已有的外部依赖")
    if any(set(task.dependencies) - allowed_dependencies for task in tasks):
        raise validation_failed("局部细化新增了范围外的依赖")
    if not all(reference in replacement.inputs for reference in target.inputs):
        raise validation_failed("补丁必须保留目标任务已有的输入")

    linked = {target.task_id}
    while True:
        previous = len(linked)
        for task in tasks:
            in_scope = set(task.dependencies) & local_ids
            if task.task_id in linked or in_scope & linked:
                linked.add(task.task_id)
                linked.update(in_scope)
        if len(linked) == previous:
            break
    if linked != local_ids:
        raise validation_failed("新增任务须通过依赖与指定任务相连")

    requirement_ids = set(target.source_requirement_ids)
    coverage = {requirement_id for task in tasks for requirement_id in task.source_requirement_ids}
    if coverage != requirement_ids:
        raise validation_failed("局部细化必须保留目标覆盖的原需求，且不得扩大需求范围")
    if replacement == target and not added:
        raise validation_failed("细化未产生任务变更")
    return [replacement if task.task_id == target.task_id else task for task in base.tasks] + added


def _affected_task_ids(tasks: list[Task], patch: TaskPatch) -> list[str]:
    affected = {operation.task.task_id for operation in patch.operations}
    while True:
        dependents = {task.task_id for task in tasks if affected.intersection(task.dependencies)}
        if dependents.issubset(affected):
            return sorted(affected)
        affected.update(dependents)


async def _generate_real(
    settings: Settings, request: TaskPatchPreviewRequest, base: PlanRevision, spec: SpecRevision, selected: Task,
    config: PlanningConfig | None,
):
    refiner = config.roles.refiner if config and config.roles else None
    configured_model = (refiner.model if refiner else None) or (config.model if config else "configured-default")
    model = resolve_model(settings, request.model or configured_model)
    api_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not api_key:
        raise validation_failed("后端尚未配置 DeepSeek 凭据")
    try:
        provider = DeepSeekProvider(api_key=api_key, allowed_models=configured_limits((model,)))
    except ValueError:
        raise validation_failed("DeepSeek 局部细化配置无效") from None
    async with provider:
        try:
            return await generate_refinement(
                provider, model=model, base=base, spec=spec, target=selected, instructions=request.instructions,
                refiner=refiner,
            )
        except (BudgetError, ProviderFailure, RefinementError) as exc:
            raise validation_failed(f"局部细化失败：{exc}") from None


def preview(
    session: Session, revision_id: str, request: TaskPatchPreviewRequest, settings: Settings,
) -> TaskPatchPreview:
    base = _current_base(session, revision_id, request.base_hash)
    target = _target(base, request.target_task_id)
    spec, _ = repos.get_spec_revision(session, str(base.spec_revision_id))
    usage = None
    if request.mode is PlanningMode.TEST:
        # Fixture 可确定地预览修改，不改变验收、证据或已有依赖。
        suffix = f"\n细化说明：{request.instructions}"
        description = target.description[:4000 - len(suffix)] + suffix
        model_tasks = [Task.model_validate({**target.model_dump(), "description": description})]
    else:
        config = None
        if base.planning_run_id:
            run = repos.get_planning_run_row(session, str(base.planning_run_id))
            config = PlanningConfig.model_validate_json(run.config_json)
        session.rollback()
        model_tasks, usage = asyncio.run(_generate_real(settings, request, base, spec, target, config))
        _current_base(session, revision_id, request.base_hash)

    patch = TaskPatch(
        schema_version="1.0", base_plan_revision_id=base.id, base_hash=base.hash,
        spec_revision_id=base.spec_revision_id, target_task_id=target.task_id,
        operations=[
            TaskPatchOperation(op="replace" if task.task_id == target.task_id else "add", task=task)
            for task in model_tasks
        ],
        reason=request.instructions,
    )
    changed = _in_scope_tasks(base, patch)
    report = build_plan(changed, spec.content, base.policy_snapshot).validation_report
    critical = [task.task_id for task in changed if any(
        assumption.impact is AssumptionImpact.CRITICAL for assumption in task.assumptions
    )]
    if critical:
        issue = make_issue(IssueCode.CRITICAL_ASSUMPTION, "/operations", "局部细化含未解决的关键假设",
                           "先补充规格中的关键信息再规划", task_ids=critical)
        report = report.model_copy(update={"valid": False, "errors": [*report.errors, issue]})
    return TaskPatchPreview(patch=patch, validation_report=report, affected_task_ids=_affected_task_ids(changed, patch),
                            usage=usage)


def apply(session: Session, revision_id: str, request: ApplyTaskPatchRequest) -> PlanRevision:
    patch = request.patch
    if str(patch.base_plan_revision_id) != revision_id:
        raise validation_failed("补丁引用的计划版本与请求不一致")
    base = _current_base(session, revision_id, patch.base_hash)
    if base.spec_revision_id != patch.spec_revision_id:
        raise validation_failed("补丁引用的规格与计划版本不一致")
    changed = _in_scope_tasks(base, patch)
    return plan_service.append_plan_revision(session, str(base.plan_id), SavePlanRevisionRequest(
        expected_revision=base.revision,
        parent_revision_id=base.id,
        spec_revision_id=base.spec_revision_id,
        planning_run_id=base.planning_run_id,
        name=request.name,
        policy=base.policy_snapshot,
        tasks=changed,
        confirmed_assumption_ids=request.confirmed_assumption_ids,
        layout=repos.get_layout(session, revision_id),
    ))
