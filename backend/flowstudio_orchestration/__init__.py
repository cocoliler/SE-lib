"""FlowStudio 确定性编排器（T05，D 负责）。

设计依据：`tech/docs/system-architecture.md` 第 7、8 节与 `docs/architecture/ORCHESTRATION_ENGINE.md`。
本包只依赖 `tech/flowstudio_contracts`（T01），不依赖 T02 的 FastAPI/仓储，
因此可以独立开发和验收；HTTP 路由、事务与 CAS 由 T02/T07 负责接线。

用法：

    from flowstudio_orchestration import build_plan, validate_workflow

    derivation = build_plan(tasks, spec_content, policy)          # PlanDerivation
    report = validate_workflow(tasks, spec_content, policy)       # ValidationReport

验收：

    cd backend && python -m unittest discover -s tests -v

调用前需让 `flowstudio_contracts` 可导入（`pip install -e tech`，或把仓库的 `tech/`
加入 PYTHONPATH）。测试文件自带路径引导，无需安装。
"""

from __future__ import annotations

from .engine import (
    OrchestrationInputError,
    OrchestrationLimitError,
    build_plan,
    compute_coverage,
    compute_input_hash,
    cycle_issue,
    duplicate_task_ids,
    evaluate,
    validate_workflow,
)
from .graph import (
    DependencyScan,
    find_cycles,
    group_stages,
    kahn_batches,
    scan_dependencies,
)
from .governance import assess_executability, evaluate_stage_gates, validate_stage_roles
from .incremental import analyze_impact, diff_specs, merge_tasks
from .issues import ADVISORY_CODES, issue, normalize_text, pointer, severity_for, task_path
from .rules import (
    ADVISORY_RULES,
    COVERAGE_RULES,
    RULES,
    STRUCTURAL_RULES,
    Rule,
    RuleContext,
)
from .scheduling import (
    DEFAULT_TASK_HOURS,
    compute_schedule,
    diff_plans,
    estimate_task_hours,
    find_redundant_dependencies,
    graph_issues,
    topological_order,
)

__all__ = [
    "ADVISORY_CODES",
    "ADVISORY_RULES",
    "COVERAGE_RULES",
    "DEFAULT_TASK_HOURS",
    "DependencyScan",
    "OrchestrationInputError",
    "OrchestrationLimitError",
    "RULES",
    "Rule",
    "RuleContext",
    "STRUCTURAL_RULES",
    "analyze_impact",
    "assess_executability",
    "build_plan",
    "compute_coverage",
    "compute_input_hash",
    "compute_schedule",
    "cycle_issue",
    "diff_plans",
    "diff_specs",
    "duplicate_task_ids",
    "estimate_task_hours",
    "evaluate",
    "evaluate_stage_gates",
    "find_cycles",
    "find_redundant_dependencies",
    "graph_issues",
    "group_stages",
    "issue",
    "kahn_batches",
    "merge_tasks",
    "normalize_text",
    "pointer",
    "scan_dependencies",
    "severity_for",
    "task_path",
    "topological_order",
    "validate_stage_roles",
    "validate_workflow",
]
