"""计划分析端点：关键路径、冗余依赖、可执行性、版本差异、阶段门禁。

全部是纯计算：入参自带任务全文与阈值，不读写数据库。
这样前端在"计划还没保存"时就能先做预演，也不会把分析结果误当成版本记录。
"""

from __future__ import annotations

from fastapi import APIRouter

from flowstudio_contracts.api import PlanAnalysisRequest, PlanAnalysisResponse, PlanDiffRequest
from flowstudio_contracts.governance import StageGateReport, StageGateRequest
from flowstudio_contracts.scheduling import PlanDiff
from flowstudio_orchestration import (
    assess_executability,
    compute_schedule,
    diff_plans,
    evaluate_stage_gates,
    find_redundant_dependencies,
    graph_issues,
)

router = APIRouter(tags=["analysis"])


@router.post("/plan-analyses", response_model=PlanAnalysisResponse)
def analyze_plan(payload: PlanAnalysisRequest) -> PlanAnalysisResponse:
    critical = compute_schedule(payload.tasks, payload.default_task_hours)
    issues = graph_issues(payload.tasks)
    return PlanAnalysisResponse(
        critical_path=critical,
        redundancy=find_redundant_dependencies(payload.tasks),
        executability=assess_executability(
            payload.tasks,
            critical,
            role_capacity_hours=payload.role_capacity_hours,
            duration_threshold_hours=payload.duration_threshold_hours,
            max_parallel_width=payload.max_parallel_width,
            issues=issues,
        ),
        issues=issues,
    )


@router.post("/plan-diffs", response_model=PlanDiff)
def diff_plan_versions(payload: PlanDiffRequest) -> PlanDiff:
    return diff_plans(
        payload.base_tasks,
        payload.target_tasks,
        default_hours=payload.default_task_hours,
        base_label=payload.base_label,
        target_label=payload.target_label,
    )


@router.post("/stage-gates", response_model=StageGateReport)
def evaluate_gates(payload: StageGateRequest) -> StageGateReport:
    return evaluate_stage_gates(payload.tasks, payload.completed_task_ids, payload.policy)
