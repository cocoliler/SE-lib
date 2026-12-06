"""执行交接（P5）：能力投影、交接登记与只读历史。

本模块不运行工作流；`run_id` 只是交给第三方的关联标识。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from flowstudio_contracts.api import (
    ExecutionReceipt,
    ExecutionReceiptPage,
    ExecutionRequest,
    ExecutorRegistryDocument,
)

from ..application import execution_service
from ..domain.executor_registry import executor_capabilities
from .deps import get_session, page_params

router = APIRouter(tags=["execution"])


@router.get("/execution-capabilities", response_model=ExecutorRegistryDocument)
def get_execution_capabilities(request: Request) -> ExecutorRegistryDocument:
    return executor_capabilities(request.app.state.settings).document()


@router.post("/executions", response_model=ExecutionReceipt, status_code=201)
def create_execution_handoff(
    payload: ExecutionRequest,
    session: Session = Depends(get_session),
) -> ExecutionReceipt:
    receipt = execution_service.handoff(session, payload)
    session.commit()
    return receipt


@router.get(
    "/workflow-versions/{version_id}/executions", response_model=ExecutionReceiptPage
)
def list_execution_handoffs(
    version_id: str,
    params: tuple[int, str | None] = Depends(page_params),
    session: Session = Depends(get_session),
) -> ExecutionReceiptPage:
    limit, cursor = params
    return execution_service.list_handoffs(session, version_id, limit, cursor)
