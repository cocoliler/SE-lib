"""Deterministic preflight and explainable complexity before model calls."""

from __future__ import annotations

import re
from dataclasses import dataclass

from flowstudio_contracts import DesignSpecContent, Requirement, RequirementKind, RequirementPriority
from flowstudio_contracts.constants import MAX_BLOCKING_QUESTIONS

_PLACEHOLDER = re.compile(r"^(?:待定|待补充|待确认|未确定|tbd|todo|未填写|未知)[。！？.!?？]*$", re.IGNORECASE)
_RISK_SIGNALS = (
    ("并发与一致性", ("并发", "幂等", "一致性", "concurrent", "idempotent", "consistency")),
    ("权限与隐私", ("权限", "隐私", "鉴权", "permission", "privacy", "authorization")),
    ("外部依赖", ("第三方", "外部系统", "third-party", "external system", "integration")),
    ("故障与恢复", ("失败恢复", "回滚", "rollback", "disaster recovery", "failover")),
)


@dataclass(frozen=True, slots=True)
class Complexity:
    score: int
    reasons: tuple[str, ...]

    @property
    def high(self) -> bool:
        return self.score >= 5


@dataclass(frozen=True, slots=True)
class SpecAnalysis:
    complexity: Complexity
    by_requirement: dict[str, Complexity]
    blocking_questions: tuple[str, ...]


def score_requirements(requirements: list[Requirement]) -> Complexity:
    score = 0
    reasons: list[str] = []
    if len(requirements) >= 3:
        score += 3
        reasons.append(f"涉及 {len(requirements)} 条需求")
    criteria_count = sum(len(item.acceptance_criteria) for item in requirements)
    if criteria_count >= 5:
        score += 2
        reasons.append(f"涉及 {criteria_count} 项验收条件")
    if any(item.kind is RequirementKind.NONFUNCTIONAL for item in requirements):
        score += 1
        reasons.append("覆盖非功能约束")
    material = " ".join(text for item in requirements for text in (item.text, *item.acceptance_criteria)).casefold()
    for reason, terms in _RISK_SIGNALS:
        if any(term in material for term in terms):
            score += 2
            reasons.append(reason)
    return Complexity(score, tuple(reasons))


def analyze_spec(spec: DesignSpecContent) -> SpecAnalysis:
    """只把明确占位且必须完成的需求列为阻断，避免把文本推断当成事实。"""
    questions = [
        f"请补充必需需求 {item.id} 的可验收行为和判断条件。"
        for item in spec.requirements
        if item.priority is RequirementPriority.MUST and (
            _PLACEHOLDER.fullmatch(item.text)
            or all(_PLACEHOLDER.fullmatch(criterion) for criterion in item.acceptance_criteria)
        )
    ]
    # 规格可有 200 条需求，单次返回契约最多容纳 30 项阻断提示。
    if len(questions) > MAX_BLOCKING_QUESTIONS:
        visible = MAX_BLOCKING_QUESTIONS - 1
        questions = questions[:visible] + [f"还有 {len(questions) - visible} 条必需需求使用占位描述，请一并补齐。"]
    return SpecAnalysis(
        complexity=score_requirements(spec.requirements),
        by_requirement={item.id: score_requirements([item]) for item in spec.requirements},
        blocking_questions=tuple(questions),
    )
