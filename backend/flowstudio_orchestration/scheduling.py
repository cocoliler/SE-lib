"""调度分析：工期解析、CPM 关键路径、角色负载、冗余依赖、计划版本差异。

设计约定：
- 工期一律取区间中点作为期望值；缺省时用启发式估值，并标记 `assumed`，
  让前端能区分"任务自报"和"系统推的"。
- 浮点比较统一走 `_close`，避免 0.1+0.2 之类的误差把关键任务判丢。
- 有环时不做 CPM，也不做冗余检测：环上的"最长路径"没有业务含义，
  静默给一个数比不给更危险。版本差异同理，对应工期给 None 而不是 0。
- 输出装不下时抛 `OrchestrationLimitError`（→ 422）或显式标记截断，
  绝不让契约校验在响应序列化时才失败（那会是 500）。
"""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping, Sequence

from flowstudio_contracts import (
    CriticalPathReport,
    EdgeDelta,
    EffortSource,
    PlanDiff,
    RedundantDependency,
    RedundancyReport,
    RoleLoad,
    Task,
    TaskChangeKind,
    TaskDelta,
    TaskEdge,
    TaskPriority,
    TaskSchedule,
)
from flowstudio_contracts.constants import MAX_ANALYSIS_ISSUES, MAX_ANALYSIS_TASKS

from .engine import OrchestrationLimitError, cycle_issue
from .graph import find_cycles, scan_dependencies

DEFAULT_TASK_HOURS = 4.0
MIN_TASK_HOURS = 1.0
MAX_TASK_HOURS = 40.0
_EPS = 1e-6


def _close(left: float, right: float, tolerance: float = _EPS) -> bool:
    return abs(left - right) <= tolerance


def estimate_task_hours(
    task: Task, default_hours: float = DEFAULT_TASK_HOURS
) -> tuple[float, EffortSource]:
    """解析任务工期：自报区间取中点，缺失时按交付物/验收/依赖数量启发式估值。

    估值上限 40 小时是刻意的：超过一周的任务本来就该拆，给一个具体数字
    反而会掩盖"这个任务粒度太粗"的问题。
    """
    effort = task.estimated_effort
    if effort is not None:
        midpoint = (effort.min_hours + effort.max_hours) / 2
        return round(midpoint, 4), EffortSource.DECLARED

    hours = default_hours
    hours += 0.5 * len(task.deliverables)
    hours += 0.5 * len(task.acceptance_criteria)
    hours += 0.25 * len(task.dependencies)
    if task.priority is TaskPriority.HIGH:
        hours += 1.0
    return round(min(max(hours, MIN_TASK_HOURS), MAX_TASK_HOURS), 4), EffortSource.ASSUMED


def topological_order(
    nodes: Sequence[str],
    children: Mapping[str, Sequence[str]],
    parents: Mapping[str, Sequence[str]],
) -> list[str] | None:
    """Kahn 拓扑排序；返回 None 表示有环，不能继续算 CPM。"""
    indegree = {node: len(parents.get(node, ())) for node in nodes}
    ready = deque(sorted(node for node, degree in indegree.items() if degree == 0))
    order: list[str] = []
    while ready:
        node = ready.popleft()
        order.append(node)
        for target in children.get(node, ()):
            indegree[target] -= 1
            if indegree[target] == 0:
                ready.append(target)
    return order if len(order) == len(nodes) else None


def _critical_chain(
    order: Sequence[str],
    children: Mapping[str, Sequence[str]],
    parents: Mapping[str, Sequence[str]],
    earliest_start: Mapping[str, float],
    earliest_finish: Mapping[str, float],
    latest_start: Mapping[str, float],
    durations: Mapping[str, float],
) -> list[str]:
    """从最晚完工的终端任务回溯一条浮动时间为 0 的链。

    多个前驱都满足条件时取工期最长的一个，保证同一输入永远得到同一条路径。
    """
    terminals = [node for node in order if not children.get(node)]
    if not terminals:
        return []
    current = max(terminals, key=lambda node: (earliest_finish[node], node))
    chain = [current]
    seen = {current}
    while True:
        candidates = [
            parent
            for parent in parents.get(current, ())
            if _close(latest_start[parent], earliest_start[parent])
            and _close(earliest_finish[parent], earliest_start[current])
            and parent not in seen
        ]
        if not candidates:
            break
        current = max(candidates, key=lambda node: (durations[node], node))
        chain.append(current)
        seen.add(current)
    chain.reverse()
    return chain


def compute_schedule(
    tasks: Sequence[Task], default_hours: float = DEFAULT_TASK_HOURS
) -> CriticalPathReport:
    """CPM 正推/逆推：给出每个任务的 ES/EF/LS/LF 与浮动时间。"""
    scan = scan_dependencies(tasks)
    nodes = [task.task_id for task in tasks]
    order = topological_order(nodes, scan.children, scan.parents)
    if order is None:
        return CriticalPathReport(
            valid=False,
            schedules=[],
            critical_path=[],
            project_duration_hours=0.0,
            assumed_duration_count=0,
            role_loads=[],
            bottleneck_task_ids=[],
        )

    durations: dict[str, float] = {}
    sources: dict[str, EffortSource] = {}
    for task in tasks:
        hours, source = estimate_task_hours(task, default_hours)
        durations[task.task_id] = hours
        sources[task.task_id] = source

    earliest_start: dict[str, float] = {}
    earliest_finish: dict[str, float] = {}
    for node in order:
        start = max((earliest_finish[parent] for parent in scan.parents.get(node, ())), default=0.0)
        earliest_start[node] = round(start, 4)
        earliest_finish[node] = round(start + durations[node], 4)
    project_duration = max(earliest_finish.values(), default=0.0)

    latest_start: dict[str, float] = {}
    latest_finish: dict[str, float] = {}
    for node in reversed(order):
        finish = min(
            (latest_start[child] for child in scan.children.get(node, ())),
            default=project_duration,
        )
        latest_finish[node] = round(finish, 4)
        latest_start[node] = round(finish - durations[node], 4)

    schedules: list[TaskSchedule] = []
    for task in tasks:
        node = task.task_id
        total_float = max(round(latest_start[node] - earliest_start[node], 4), 0.0)
        schedules.append(
            TaskSchedule(
                task_id=node,
                duration_hours=durations[node],
                effort_source=sources[node],
                earliest_start=earliest_start[node],
                earliest_finish=earliest_finish[node],
                latest_start=latest_start[node],
                latest_finish=latest_finish[node],
                total_float=total_float,
                is_critical=_close(total_float, 0.0),
            )
        )

    chain = _critical_chain(
        order, scan.children, scan.parents, earliest_start, earliest_finish, latest_start, durations
    )
    critical_ids = {schedule.task_id for schedule in schedules if schedule.is_critical}
    return CriticalPathReport(
        valid=True,
        schedules=schedules,
        critical_path=chain,
        project_duration_hours=project_duration,
        assumed_duration_count=sum(1 for source in sources.values() if source is EffortSource.ASSUMED),
        role_loads=_role_loads(tasks, durations, critical_ids),
        bottleneck_task_ids=_bottlenecks(tasks, durations, chain),
    )


def _role_loads(
    tasks: Sequence[Task], durations: Mapping[str, float], critical_ids: set[str]
) -> list[RoleLoad]:
    counts: dict[str, int] = {}
    totals: dict[str, float] = {}
    criticals: dict[str, float] = {}
    for task in tasks:
        role = task.assigned_role
        counts[role] = counts.get(role, 0) + 1
        totals[role] = totals.get(role, 0.0) + durations[task.task_id]
        if task.task_id in critical_ids:
            criticals[role] = criticals.get(role, 0.0) + durations[task.task_id]
    return [
        RoleLoad(
            role=role,
            task_count=counts[role],
            total_hours=round(totals[role], 4),
            critical_hours=round(criticals.get(role, 0.0), 4),
        )
        for role in sorted(counts)
    ]


def _bottlenecks(tasks: Sequence[Task], durations: Mapping[str, float], chain: Sequence[str]) -> list[str]:
    """瓶颈 = 关键路径上耗时最长的三个任务；路径为空时退化为全局最长的三个。"""
    pool = list(chain) if chain else [task.task_id for task in tasks]
    return sorted(pool, key=lambda node: (-durations.get(node, 0.0), node))[:3]


def _reachability(
    nodes: Sequence[str], children: Mapping[str, Sequence[str]]
) -> dict[str, frozenset[str]]:
    """迭代式后序 DFS 计算每个节点的可达集合；前提是无环。"""
    reach: dict[str, frozenset[str]] = {}
    for root in nodes:
        if root in reach:
            continue
        stack: list[tuple[str, bool]] = [(root, False)]
        while stack:
            node, expanded = stack.pop()
            if node in reach:
                continue
            if expanded:
                collected: set[str] = set()
                for child in children.get(node, ()):
                    collected.add(child)
                    collected |= reach.get(child, frozenset())
                reach[node] = frozenset(collected)
            else:
                stack.append((node, True))
                for child in children.get(node, ()):
                    if child not in reach:
                        stack.append((child, False))
    return reach


def _path_between(
    source: str, start: str, target: str, children: Mapping[str, Sequence[str]]
) -> list[str]:
    """BFS 求 start→target 的短路径，返回整条替代路径（含 source 前缀）。"""
    if start == target:
        return [source, start]
    queue: deque[list[str]] = deque([[start]])
    seen = {start}
    while queue:
        path = queue.popleft()
        for child in children.get(path[-1], ()):
            if child in seen:
                continue
            if child == target:
                return [source, *path, child]
            seen.add(child)
            queue.append([*path, child])
    return [source, start, target]


def find_redundant_dependencies(tasks: Sequence[Task]) -> RedundancyReport:
    """识别传递冗余边：source→target 若能经由其它后继绕到，就是多余的。

    明细最多列 MAX_ANALYSIS_TASKS 条；超出时 truncated=true，
    `redundant_edge_count` 与 `optimized_edge_count` 仍按真实总数算。
    """
    scan = scan_dependencies(tasks)
    nodes = [task.task_id for task in tasks]
    if topological_order(nodes, scan.children, scan.parents) is None:
        return RedundancyReport(
            total_edges=len(scan.edges),
            redundant_edge_count=0,
            redundant_edges=[],
            truncated=False,
            optimized_edge_count=len(scan.edges),
        )

    reach = _reachability(nodes, scan.children)
    found: list[tuple[str, str, str]] = []
    for node in nodes:
        direct = list(scan.children.get(node, ()))
        if len(direct) < 2:
            continue
        for target in direct:
            for via in direct:
                if via == target or target not in reach.get(via, frozenset()):
                    continue
                found.append((node, target, via))
                break

    reported = [
        RedundantDependency(
            source=node,
            target=target,
            reachable_via=via,
            path=_path_between(node, via, target, scan.children),
        )
        for node, target, via in found[:MAX_ANALYSIS_TASKS]
    ]
    return RedundancyReport(
        total_edges=len(scan.edges),
        redundant_edge_count=len(found),
        redundant_edges=reported,
        truncated=len(found) > len(reported),
        optimized_edge_count=len(scan.edges) - len(found),
    )


def _task_payload(task: Task) -> dict:
    return task.model_dump(mode="json", by_alias=True)


def _changed_fields(before: Task, after: Task) -> list[str]:
    left = _task_payload(before)
    right = _task_payload(after)
    return sorted(key for key in set(left) | set(right) if left.get(key) != right.get(key))


def _edge_set(tasks: Sequence[Task]) -> dict[tuple[str, str], TaskEdge]:
    return {(edge.source, edge.target): edge for edge in scan_dependencies(tasks).edges}


def diff_plans(
    base_tasks: Sequence[Task],
    target_tasks: Sequence[Task],
    default_hours: float = DEFAULT_TASK_HOURS,
    base_label: str | None = None,
    target_label: str | None = None,
) -> PlanDiff:
    """对比两个计划版本：任务增删改、依赖边增删、以及各自的关键路径工期。"""
    before = {task.task_id: task for task in base_tasks}
    after = {task.task_id: task for task in target_tasks}

    added = sorted(set(after) - set(before))
    removed = sorted(set(before) - set(after))
    modified = sorted(
        task_id
        for task_id in set(before) & set(after)
        if _task_payload(before[task_id]) != _task_payload(after[task_id])
    )

    deltas = [TaskDelta(task_id=task_id, kind=TaskChangeKind.ADDED, changed_fields=[]) for task_id in added]
    deltas += [TaskDelta(task_id=task_id, kind=TaskChangeKind.REMOVED, changed_fields=[]) for task_id in removed]
    deltas += [
        TaskDelta(
            task_id=task_id,
            kind=TaskChangeKind.MODIFIED,
            changed_fields=_changed_fields(before[task_id], after[task_id]),
        )
        for task_id in modified
    ]

    before_edges = _edge_set(base_tasks)
    after_edges = _edge_set(target_tasks)
    edge_delta = EdgeDelta(
        added=[after_edges[key] for key in sorted(set(after_edges) - set(before_edges))],
        removed=[before_edges[key] for key in sorted(set(before_edges) - set(after_edges))],
    )

    base_schedule = compute_schedule(base_tasks, default_hours)
    target_schedule = compute_schedule(target_tasks, default_hours)

    total = len(added) + len(removed) + len(modified)
    notes: list[str] = []
    if total == 0 and not edge_delta.added and not edge_delta.removed:
        summary = "两个版本的任务与依赖完全一致"
    else:
        if added:
            notes.append(f"新增 {len(added)} 条任务")
        if removed:
            notes.append(f"删除 {len(removed)} 条任务")
        if modified:
            notes.append(f"修改 {len(modified)} 条任务")
        if edge_delta.added or edge_delta.removed:
            notes.append(f"依赖 +{len(edge_delta.added)} / -{len(edge_delta.removed)}")
        summary = "；".join(notes)
    if not base_schedule.valid:
        summary += "；基线版本存在循环依赖，工期不可计算"
    if not target_schedule.valid:
        summary += "；目标版本存在循环依赖，工期不可计算"

    return PlanDiff(
        base_label=base_label,
        target_label=target_label,
        added_task_ids=added,
        removed_task_ids=removed,
        modified_task_ids=modified,
        task_deltas=deltas,
        edge_delta=edge_delta,
        base_valid=base_schedule.valid,
        target_valid=target_schedule.valid,
        duration_before_hours=(
            base_schedule.project_duration_hours if base_schedule.valid else None
        ),
        duration_after_hours=(
            target_schedule.project_duration_hours if target_schedule.valid else None
        ),
        summary=summary,
    )


def graph_issues(tasks: Sequence[Task]) -> list:
    """汇总图级缺陷：依赖扫描缺陷 + 用引擎同一套实现定位的环。

    环的 task_ids/edges 与 `build_plan` 的 CYCLE 缺陷逐字段一致——
    同一个错误码不能在两个入口有不同的定位语义。
    """
    scan = scan_dependencies(tasks)
    nodes = [task.task_id for task in tasks]
    result = list(scan.issues)
    if topological_order(nodes, scan.children, scan.parents) is None:
        result.extend(cycle_issue(cycle) for cycle in find_cycles(nodes, scan.children))
    if len(result) > MAX_ANALYSIS_ISSUES:
        raise OrchestrationLimitError(
            "图缺陷数量超出单次分析可返回的上限",
            limit=MAX_ANALYSIS_ISSUES,
            actual=len(result),
        )
    return result


__all__ = [
    "DEFAULT_TASK_HOURS",
    "compute_schedule",
    "diff_plans",
    "estimate_task_hours",
    "find_redundant_dependencies",
    "graph_issues",
    "topological_order",
]
