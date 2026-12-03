"""规划请求：创建（202）、轮询、读取候选任务。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy import update
from sqlalchemy.orm import Session

from flowstudio_contracts import PlanningMode, PlanningStatus, PlanningStrategy
from flowstudio_contracts.constants import MAX_PLANNING_ATTEMPTS, TOKEN_RESERVE_PER_RUN
from flowstudio_contracts.api import (
    CreatePlanningRunRequest,
    PlanningRunTasksResponse,
)
from flowstudio_contracts.planning import PlanningRun, PlanningRunCreated

from ..errors import queue_full, result_not_ready, validation_failed
from ..persistence import repos
from ..persistence.tables import PlanningRunRow
from ..providers.model_config import resolve_model
from . import idempotency as idem
from .deps import get_session

router = APIRouter(prefix="/planning-runs", tags=["planning"])


@router.post("", response_model=PlanningRunCreated, status_code=202)
def create_planning_run(
    payload: CreatePlanningRunRequest,
    request: Request,
    session: Session = Depends(get_session),
):
    with request.app.state.queue.admission_lock:
        return _create_planning_run(payload, request, session)


def _create_planning_run(payload, request, session):
    canonical = payload.model_dump(mode="json", by_alias=True)
    # 历史幂等键采用扩展前的请求形状。
    if payload.config.strategy is PlanningStrategy.AUTO:
        canonical["config"].pop("strategy")
    if payload.config.roles is None:
        canonical["config"].pop("roles")
    context = idem.read(request, canonical)
    cached = idem.replay(session, context)
    if cached is not None:
        return cached

    spec_revision, _ = repos.get_spec_revision(session, str(payload.spec_revision_id))

    engine = request.app.state.engine
    settings = request.app.state.settings

    if payload.mode is PlanningMode.TEST and payload.fixture_id not in engine.fixtures():
        raise validation_failed(f"fixture {payload.fixture_id} 不存在")

    roles = payload.config.roles
    if roles is not None:
        roles = roles.model_copy(update={
            name: role.model_copy(update={"model": resolve_model(settings, role.model)})
            for name in type(roles).model_fields
            if (role := getattr(roles, name)) is not None and role.model is not None
        })
    config = payload.config.model_copy(update={
        "model": resolve_model(settings, payload.config.model), "roles": roles,
    })

    if not request.app.state.queue.has_capacity():
        raise queue_full()

    run = repos.create_planning_run(
        session,
        str(spec_revision.id),
        payload.mode,
        config,
        payload.fixture_id,
    )
    body = PlanningRunCreated(
        id=run.id,
        status=PlanningStatus.QUEUED,
        poll_url=f"/api/v1/planning-runs/{run.id}",
    ).model_dump(mode="json")
    idem.store(session, context, 202, body)
    session.commit()

    request.app.state.queue.submit(run.id)
    return body


@router.get("/{run_id}", response_model=PlanningRun)
def get_planning_run(run_id: str, session: Session = Depends(get_session)):
    row = repos.get_planning_run_row(session, run_id)
    return repos.planning_run_model(row)


@router.post("/{run_id}/resume", response_model=PlanningRunCreated, status_code=202)
def resume_planning_run(run_id: str, request: Request, session: Session = Depends(get_session)):
    with request.app.state.queue.admission_lock:
        return _resume_planning_run(run_id, request, session)


def _resume_planning_run(run_id, request, session):
    context = idem.read(request, None)
    cached = idem.replay(session, context)
    if cached is not None:
        return cached
    row = repos.get_planning_run_row(session, run_id)
    run = repos.planning_run_model(row)
    if (run.status is not PlanningStatus.FAILED or run.error is None
            or run.error.code.value != "PROCESS_INTERRUPTED" or not run.progress
            or run.mode is not PlanningMode.REAL):
        raise result_not_ready("只有保存了检查点的中断运行可以继续")
    if run.progress.stage != "complete" and (
        run.progress.attempt_count >= MAX_PLANNING_ATTEMPTS
        or run.progress.accounted_tokens >= TOKEN_RESERVE_PER_RUN
    ):
        raise result_not_ready("现有运行预算已耗尽")
    queue = request.app.state.queue
    if not queue.has_capacity():
        raise queue_full()
    scheduled = session.execute(
        update(PlanningRunRow)
        .where(
            PlanningRunRow.id == run_id,
            PlanningRunRow.status == PlanningStatus.FAILED.value,
            PlanningRunRow.error_json == row.error_json,
        )
        .values(status=PlanningStatus.QUEUED.value, error_json=None)
    )
    if scheduled.rowcount != 1:
        cached = idem.replay(session, context)
        if cached is not None:
            return cached
        raise result_not_ready("规划请求已被其他操作更新")
    body = PlanningRunCreated(
        id=run_id, status=PlanningStatus.QUEUED, poll_url=f"/api/v1/planning-runs/{run_id}",
    ).model_dump(mode="json")
    idem.store(session, context, 202, body)
    session.commit()
    queue.submit(run_id)
    return body


@router.get("/{run_id}/tasks", response_model=PlanningRunTasksResponse)
def get_planning_tasks(run_id: str, session: Session = Depends(get_session)):
    row = repos.get_planning_run_row(session, run_id)
    if row.status != PlanningStatus.SUCCEEDED.value:
        raise result_not_ready(f"规划请求状态为 {row.status}")
    model = repos.planning_run_model(row)
    return PlanningRunTasksResponse(tasks=model.proposal.tasks if model.proposal else [])
