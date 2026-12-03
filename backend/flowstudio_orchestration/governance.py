"""阶段治理：角色门禁校验、准入退出判定、可执行性风险评估。

三条判定口径都写死在代码里，不交给模型：
- 角色越权用策略白名单判，缺必需角色用覆盖集合判；
- 阶段能否推进只看前序阶段的完成比例，不看任务内容；
- 可执行性只报"能被证伪的风险"，不给综合评分——分数会掩盖具体问题。

可执行性与编排器的保存门槛同口径：图上存在任何硬错误缺陷（环、缺依赖、
自依赖……）时 feasible 必为 false，不能出现"编排器拒绝保存、分析层却说可执行"。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from flowstudio_contracts import (
    AssumptionImpact,
    CriticalPathReport,
    EffortSource,
    ExecutabilityReport,
    ExecutabilityRisk,
    ExecutabilityRiskKind,
    Issue,
    IssueCode,
    IssueSeverity,
    RiskSeverity,
    StageGate,
    StageGatePolicy,
    StageGateReport,
    StageGateState,
    Task,
)
from flowstudio_contracts.constants import MAX_ANALYSIS_ISSUES

from .engine import OrchestrationLimitError
from .graph import kahn_batches, scan_dependencies
from .issues import issue, pointer, task_path

_DEFAULT_ROLE_CAPACITY_HOURS = 40.0
_DEFAULT_DURATION_THRESHOLD_HOURS = 80.0
_DEFAULT_MAX_PARALLEL_WIDTH = 5
_EPS = 1e-6


def validate_stage_roles(tasks: Sequence[Task], policy: StageGatePolicy) -> list[Issue]:
    """校验任务阶段与角色是否符合策略，并检查必需角色是否被覆盖。"""
    known_stages = set(policy.stage_order)
    rule_by_stage = {rule.stage_id: rule for rule in policy.rules}
    covered: dict[str, set[str]] = {rule.stage_id: set() for rule in policy.rules}
    issues: list[Issue] = []

    for index, task in enumerate(tasks):
        if task.stage not in known_stages:
            issues.append(
                issue(
                    IssueCode.INVALID_STAGE,
                    task_path(index, "stage"),
                    f"任务 {task.task_id} 的阶段 {task.stage} 不在阶段顺序中",
                    task_ids=[task.task_id],
                    suggestion="改用已声明阶段，或先把该阶段登记到 stage_order",
                )
            )
            continue
        rule = rule_by_stage.get(task.stage)
        if rule is None:
            continue
        if rule.allowed_roles is not None and task.assigned_role not in rule.allowed_roles:
            issues.append(
                issue(
                    IssueCode.INVALID_ROLE,
                    task_path(index, "assigned_role"),
                    f"任务 {task.task_id} 的角色 {task.assigned_role} 不允许出现在阶段 {task.stage}",
                    task_ids=[task.task_id],
                    suggestion="调整 assigned_role，或放宽该阶段的 allowed_roles",
                )
            )
        covered[task.stage].add(task.assigned_role)

    for rule in policy.rules:
        missing = [role for role in rule.required_roles if role not in covered.get(rule.stage_id, set())]
        if missing:
            issues.append(
                issue(
                    IssueCode.POLICY_UNSATISFIABLE,
                    pointer("policy", "rules"),
                    f"阶段 {rule.stage_id} 缺少必需角色：{', '.join(missing)}",
                    suggestion="补充对应角色的任务，或从 required_roles 中移除该角色",
                )
            )
    return issues


def _empty_stage_issue(stage_id: str) -> Issue:
    return issue(
        IssueCode.POLICY_UNSATISFIABLE,
        pointer("policy", "stage_order"),
        f"阶段 {stage_id} 已在策略中声明，但计划里没有任何任务，退出条件无从判定",
        suggestion="为该阶段补充任务，或从 stage_order 中移除该阶段",
    )


def evaluate_stage_gates(
    tasks: Sequence[Task],
    completed_task_ids: Sequence[str],
    policy: StageGatePolicy,
) -> StageGateReport:
    """按阶段顺序判定每个阶段的状态；完成状态由调用方传入，不落库。

    策略里声明、计划里却没有任务的阶段不算通过：那正是"漏配一个阶段"，
    把 0/0 记成 100% 会让门禁静默放行。
    """
    completed = set(completed_task_ids)
    grouped: dict[str, list[Task]] = {}
    for task in tasks:
        grouped.setdefault(task.stage, []).append(task)

    gates: list[StageGate] = []
    issues = validate_stage_roles(tasks, policy)
    active_stage_id: str | None = None
    previous_passed = True

    for stage_id in policy.stage_order:
        group = grouped.get(stage_id, [])
        total = len(group)
        done = sum(1 for task in group if task.task_id in completed)
        ratio = round(done / total, 4) if total else 0.0
        passed = total > 0 and ratio + _EPS >= policy.min_completion_ratio
        if not total:
            issues.append(_empty_stage_issue(stage_id))

        if passed:
            state = StageGateState.COMPLETED
        elif not previous_passed:
            state = StageGateState.BLOCKED
        elif active_stage_id is not None:
            state = StageGateState.NOT_STARTED
        else:
            state = StageGateState.ACTIVE if done > 0 else StageGateState.NOT_STARTED

        if active_stage_id is None and not passed:
            active_stage_id = stage_id

        gates.append(
            StageGate(
                stage_id=stage_id,
                state=state,
                total_tasks=total,
                completed_tasks=done,
                completion_ratio=ratio,
                blocking_task_ids=[task.task_id for task in group if task.task_id not in completed],
            )
        )
        previous_passed = passed

    if len(issues) > MAX_ANALYSIS_ISSUES:
        raise OrchestrationLimitError(
            "阶段门禁缺陷数量超出单次分析可返回的上限",
            limit=MAX_ANALYSIS_ISSUES,
            actual=len(issues),
        )
    return StageGateReport(
        stages=gates,
        active_stage_id=active_stage_id,
        all_stages_passed=active_stage_id is None,
        issues=issues,
    )


def _widest_batch(tasks: Sequence[Task]) -> tuple[int, list[str]]:
    """最宽并行批次的宽度与任务；有环时只看 Kahn 实际处理到的部分。"""
    scan = scan_dependencies(tasks)
    batches, _ = kahn_batches([task.task_id for task in tasks], scan.children)
    widest = max(batches, key=len, default=[])
    return len(widest), list(widest)


def assess_executability(
    tasks: Sequence[Task],
    critical_path: CriticalPathReport,
    role_capacity_hours: float = _DEFAULT_ROLE_CAPACITY_HOURS,
    duration_threshold_hours: float = _DEFAULT_DURATION_THRESHOLD_HOURS,
    max_parallel_width: int = _DEFAULT_MAX_PARALLEL_WIDTH,
    issues: Sequence[Issue] = (),
) -> ExecutabilityReport:
    """基于关键路径与角色负载识别可执行性风险；high 风险会让 feasible=false。

    `issues` 是调用方拿到的图缺陷（`graph_issues`）。其中有硬错误时补一条
    INVALID_GRAPH 高风险，口径与编排器的保存门槛一致。
    """
    risks: list[ExecutabilityRisk] = []
    blocking_codes = sorted({item.code.value for item in issues if item.severity is IssueSeverity.ERROR})
    if not critical_path.valid and IssueCode.CYCLE.value not in blocking_codes:
        blocking_codes.append(IssueCode.CYCLE.value)
    if blocking_codes:
        risks.append(
            ExecutabilityRisk(
                kind=ExecutabilityRiskKind.INVALID_GRAPH,
                severity=RiskSeverity.HIGH,
                message="依赖图存在硬错误缺陷，计划不可执行：" + "、".join(blocking_codes),
                task_ids=list(
                    dict.fromkeys(
                        task_id
                        for item in issues
                        if item.severity is IssueSeverity.ERROR
                        for task_id in item.task_ids
                    )
                ),
            )
        )

    if critical_path.valid:
        for load in critical_path.role_loads:
            if load.total_hours <= role_capacity_hours:
                continue
            overload = load.total_hours / role_capacity_hours
            risks.append(
                ExecutabilityRisk(
                    kind=ExecutabilityRiskKind.ROLE_OVERLOAD,
                    severity=RiskSeverity.HIGH if overload >= 1.5 else RiskSeverity.MEDIUM,
                    message=(
                        f"角色 {load.role} 承担 {load.total_hours:g} 小时，"
                        f"超过 {role_capacity_hours:g} 小时的容量上限"
                    ),
                    task_ids=[
                        task.task_id for task in tasks if task.assigned_role == load.role
                    ],
                )
            )

        if critical_path.project_duration_hours > duration_threshold_hours:
            risks.append(
                ExecutabilityRisk(
                    kind=ExecutabilityRiskKind.CRITICAL_PATH_LONG,
                    severity=RiskSeverity.MEDIUM,
                    message=(
                        f"关键路径总时长 {critical_path.project_duration_hours:g} 小时，"
                        f"超过 {duration_threshold_hours:g} 小时的预警线"
                    ),
                    task_ids=list(critical_path.critical_path),
                )
            )

        assumed_critical = [
            schedule.task_id
            for schedule in critical_path.schedules
            if schedule.is_critical and schedule.effort_source is EffortSource.ASSUMED
        ]
        if assumed_critical:
            risks.append(
                ExecutabilityRisk(
                    kind=ExecutabilityRiskKind.UNESTIMATED_CRITICAL_TASK,
                    severity=RiskSeverity.MEDIUM,
                    message=f"{len(assumed_critical)} 个关键任务没有自报工期，当前排期基于规则估值",
                    task_ids=assumed_critical,
                )
            )

        critical_ids = {schedule.task_id for schedule in critical_path.schedules if schedule.is_critical}
        for task in tasks:
            if task.task_id not in critical_ids:
                continue
            if any(item.impact is AssumptionImpact.CRITICAL for item in task.assumptions):
                risks.append(
                    ExecutabilityRisk(
                        kind=ExecutabilityRiskKind.CRITICAL_ASSUMPTION_ON_PATH,
                        severity=RiskSeverity.HIGH,
                        message=f"关键任务 {task.task_id} 带有未解决的关键假设，排期不可信",
                        task_ids=[task.task_id],
                    )
                )

    width, widest_batch = _widest_batch(tasks)
    if width > max_parallel_width:
        risks.append(
            ExecutabilityRisk(
                kind=ExecutabilityRiskKind.WIDE_PARALLEL_BATCH,
                severity=RiskSeverity.MEDIUM,
                message=f"最宽并行批次有 {width} 个任务，可能超出可投入人力",
                task_ids=widest_batch,
            )
        )

    if len(risks) > MAX_ANALYSIS_ISSUES:
        raise OrchestrationLimitError(
            "可执行性风险数量超出单次分析可返回的上限",
            limit=MAX_ANALYSIS_ISSUES,
            actual=len(risks),
        )
    feasible = not any(risk.severity is RiskSeverity.HIGH for risk in risks)
    return ExecutabilityReport(
        feasible=feasible,
        risks=risks,
        role_load_threshold_hours=role_capacity_hours,
        duration_threshold_hours=duration_threshold_hours,
        max_parallel_width=max_parallel_width,
    )


__all__ = [
    "assess_executability",
    "evaluate_stage_gates",
    "validate_stage_roles",
]
