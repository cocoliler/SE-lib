"""规格变更分析（C3.1-C3.3）：只读比较两个规格版本并报告任务影响。

不写库、不改任务、不产生新版本；用户确认影响范围后再走正常的保存流程。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from flowstudio_contracts import IssueCode
from flowstudio_contracts.change import SpecChangeRequest, SpecChangeResponse
from flowstudio_orchestration import analyze_impact, build_plan, diff_specs

from ..errors import make_issue, validation_failed
from ..persistence import repos
from .deps import get_session

router = APIRouter(tags=["changes"])


@router.post("/spec-changes", response_model=SpecChangeResponse)
def analyze_spec_change(
    payload: SpecChangeRequest,
    session: Session = Depends(get_session),
):
    base, base_row = repos.get_spec_revision(session, str(payload.base_revision_id))
    target, target_row = repos.get_spec_revision(session, str(payload.target_revision_id))
    if base_row.project_id != target_row.project_id:
        raise validation_failed(
            "两个规格版本不属于同一项目",
            [
                make_issue(
                    IssueCode.SOURCE_MISMATCH,
                    "/target_revision_id",
                    "跨项目的规格版本不能比较",
                    "改用同一项目下的两个规格版本",
                )
            ],
        )

    diff = diff_specs(
        base.content,
        target.content,
        base_revision_id=str(base.id),
        target_revision_id=str(target.id),
    )
    impact = analyze_impact(diff, payload.tasks)
    preview = build_plan(payload.tasks, target.content, payload.policy)
    return SpecChangeResponse(diff=diff, impact=impact, preview=preview)


__all__ = ["router"]
