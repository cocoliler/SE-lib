"""工作流草稿与冻结版本（P1）：注册表、创建、导入、读取、保存、校验、冻结、恢复、导出。

所有请求/响应模型来自 `flowstudio_contracts`；业务不变量在 `workflow_service`，
本层只负责幂等、分页与事务提交。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from flowstudio_contracts.api import (
    ApplyWorkflowPlanRequest,
    CreateWorkflowDraftRequest,
    CreateWorkflowPlanRequest,
    FreezeWorkflowRequest,
    ImportWorkflowRequest,
    PreviewWorkflowPlanRequest,
    RestoreWorkflowRequest,
    SuggestWorkflowPatchRequest,
    WorkflowDefinitionValidationRequest,
    WorkflowDraft,
    WorkflowDraftPage,
    WorkflowDraftWriteRequest,
    WorkflowExportBundle,
    WorkflowLayout,
    WorkflowLayoutWriteRequest,
    WorkflowPatch,
    WorkflowPatchPreview,
    WorkflowPlanPreview,
    WorkflowVersion,
    WorkflowVersionSummaryPage,
)
from flowstudio_contracts.node_registry import NodeRegistryDocument, registry_document
from flowstudio_contracts.workflow_nodes import WorkflowValidationReport

from ..application import workflow_plan_service, workflow_service
from ..domain.capabilities import configured_capabilities
from ..errors import validation_failed
from ..persistence import repos
from . import idempotency as idem
from .deps import get_session, get_workflow_engine, page_params

router = APIRouter(tags=["workflows"])


@router.get("/node-registry", response_model=NodeRegistryDocument)
def get_node_registry(request: Request) -> NodeRegistryDocument:
    return registry_document(configured_capabilities(request.app.state.settings))


@router.post(
    "/projects/{project_id}/workflow-plan-drafts/preview", response_model=WorkflowPlanPreview
)
def preview_workflow_plan_draft(
    project_id: str,
    payload: PreviewWorkflowPlanRequest,
    session: Session = Depends(get_session),
):
    """展开 planner 草案并校验；只读，不落库、不占版本号。"""

    return workflow_plan_service.preview_draft(
        session, project_id, payload.plan_revision_id, payload.draft, payload.workflow_type
    )


@router.post("/projects/{project_id}/workflow-plans", response_model=WorkflowPlanPreview)
def create_workflow_plan(
    project_id: str,
    payload: CreateWorkflowPlanRequest,
    engine=Depends(get_workflow_engine),
    session: Session = Depends(get_session),
):
    """生成草案并立即展开校验；deterministic 不调模型，test/real 由引擎负责。"""

    return workflow_plan_service.generate_preview(session, project_id, payload, engine)


@router.post(
    "/projects/{project_id}/workflow-plan-drafts/apply",
    response_model=WorkflowDraft,
    status_code=201,
)
def apply_workflow_plan_draft(
    project_id: str,
    payload: ApplyWorkflowPlanRequest,
    request: Request,
    session: Session = Depends(get_session),
):
    """校验通过后落库；同一草案只应用一次，重复应用返回 422。"""

    context = idem.read(request, payload)
    cached = idem.replay(session, context)
    if cached is not None:
        return cached
    draft = workflow_plan_service.apply_draft(session, project_id, payload)
    idem.store(session, context, 201, draft.model_dump(mode="json"))
    session.commit()
    return draft


@router.post("/projects/{project_id}/workflows", response_model=WorkflowDraft, status_code=201)
def create_workflow_draft(
    project_id: str,
    payload: CreateWorkflowDraftRequest,
    request: Request,
    session: Session = Depends(get_session),
):
    context = idem.read(request, payload)
    cached = idem.replay(session, context)
    if cached is not None:
        return cached

    draft = workflow_service.create_draft(session, project_id, payload)
    idem.store(session, context, 201, draft.model_dump(mode="json"))
    session.commit()
    return draft


@router.get("/projects/{project_id}/workflows", response_model=WorkflowDraftPage)
def list_workflow_drafts(
    project_id: str,
    session: Session = Depends(get_session),
    page: tuple[int, str | None] = Depends(page_params),
):
    limit, cursor = page
    try:
        items, next_cursor = workflow_service.list_drafts(session, project_id, limit, cursor)
    except ValueError as exc:
        raise validation_failed("cursor 不合法") from exc
    return WorkflowDraftPage(items=items, next_cursor=next_cursor)


@router.get("/workflows/{workflow_id}", response_model=WorkflowDraft)
def get_workflow_draft(workflow_id: str, session: Session = Depends(get_session)):
    return workflow_service.get_draft(session, workflow_id)


@router.put("/workflows/{workflow_id}", response_model=WorkflowDraft)
def save_workflow_draft(
    workflow_id: str,
    payload: WorkflowDraftWriteRequest,
    request: Request,
    session: Session = Depends(get_session),
):
    context = idem.read(request, payload)
    cached = idem.replay(session, context)
    if cached is not None:
        return cached

    draft = workflow_service.save_draft(session, workflow_id, payload)
    idem.store(session, context, 200, draft.model_dump(mode="json"))
    session.commit()
    return draft


@router.post("/workflows/{workflow_id}/patch/preview", response_model=WorkflowPatchPreview)
def preview_patch(
    workflow_id: str,
    payload: WorkflowPatch,
    session: Session = Depends(get_session),
):
    """只读重放补丁并返回 before/after 摘要，不落库、不占 revision。"""

    return workflow_service.preview_patch(session, workflow_id, payload)


@router.post("/workflows/{workflow_id}/patch", response_model=WorkflowDraft)
def apply_patch(
    workflow_id: str,
    payload: WorkflowPatch,
    request: Request,
    session: Session = Depends(get_session),
):
    """局部修改：整体校验通过后一次 CAS 写入；失败不产生任何变更。"""

    context = idem.read(request, payload)
    cached = idem.replay(session, context)
    if cached is not None:
        return cached
    draft = workflow_service.apply_patch(session, workflow_id, payload)
    idem.store(session, context, 200, draft.model_dump(mode="json"))
    session.commit()
    return draft


@router.post("/workflows/{workflow_id}/patch/suggest", response_model=WorkflowPatch)
def suggest_patch(
    workflow_id: str,
    payload: SuggestWorkflowPatchRequest,
    session: Session = Depends(get_session),
    engine=Depends(get_workflow_engine),
):
    """按自然语言反馈让模型产出操作序列；重放复核通过才返回，不落库、不占 revision。"""

    return workflow_service.suggest_patch(session, workflow_id, payload, engine)


@router.post("/workflow-definitions/validate", response_model=WorkflowValidationReport)
def validate_workflow_definition(payload: WorkflowDefinitionValidationRequest):
    return workflow_service.validate_definition(payload)


@router.post("/workflows/{workflow_id}/versions", response_model=WorkflowVersion, status_code=201)
def freeze_workflow(
    workflow_id: str,
    payload: FreezeWorkflowRequest,
    request: Request,
    session: Session = Depends(get_session),
):
    context = idem.read(request, payload)
    cached = idem.replay(session, context)
    if cached is not None:
        return cached

    version = workflow_service.freeze(session, workflow_id, payload)
    idem.store(session, context, 201, version.model_dump(mode="json"))
    session.commit()
    return version


@router.get("/workflows/{workflow_id}/versions", response_model=WorkflowVersionSummaryPage)
def list_workflow_versions(
    workflow_id: str,
    session: Session = Depends(get_session),
    page: tuple[int, str | None] = Depends(page_params),
):
    limit, cursor = page
    try:
        items, next_cursor = workflow_service.list_versions(session, workflow_id, limit, cursor)
    except ValueError as exc:
        raise validation_failed("cursor 不合法") from exc
    return WorkflowVersionSummaryPage(items=items, next_cursor=next_cursor)


@router.get("/workflow-versions/{version_id}", response_model=WorkflowVersion)
def get_workflow_version(version_id: str, session: Session = Depends(get_session)):
    return workflow_service.get_version(session, version_id)


@router.get("/workflows/{workflow_id}/export", response_model=WorkflowExportBundle)
def export_workflow(workflow_id: str, session: Session = Depends(get_session)):
    return workflow_service.export_bundle(session, workflow_id)


@router.get("/workflows/{workflow_id}/layout", response_model=WorkflowLayout)
def get_workflow_layout(workflow_id: str, session: Session = Depends(get_session)):
    return repos.get_workflow_layout(session, workflow_id)


@router.put("/workflows/{workflow_id}/layout", response_model=WorkflowLayout)
def save_workflow_layout(
    workflow_id: str,
    payload: WorkflowLayoutWriteRequest,
    session: Session = Depends(get_session),
):
    """布局独立 CAS：冲突返回 409，不覆盖他人的画布。"""

    layout = repos.put_workflow_layout(session, workflow_id, payload)
    session.commit()
    return layout


@router.post("/projects/{project_id}/workflows/import", response_model=WorkflowDraft, status_code=201)
def import_workflow_draft(
    project_id: str,
    payload: ImportWorkflowRequest,
    request: Request,
    session: Session = Depends(get_session),
):
    context = idem.read(request, payload)
    cached = idem.replay(session, context)
    if cached is not None:
        return cached

    draft = workflow_service.import_draft(session, project_id, payload)
    idem.store(session, context, 201, draft.model_dump(mode="json"))
    session.commit()
    return draft


@router.post("/workflows/{workflow_id}/restore", response_model=WorkflowDraft)
def restore_workflow_version(
    workflow_id: str,
    payload: RestoreWorkflowRequest,
    request: Request,
    session: Session = Depends(get_session),
):
    context = idem.read(request, payload)
    cached = idem.replay(session, context)
    if cached is not None:
        return cached

    draft = workflow_service.restore_version(session, workflow_id, payload)
    idem.store(session, context, 200, draft.model_dump(mode="json"))
    session.commit()
    return draft


__all__ = ["router"]
