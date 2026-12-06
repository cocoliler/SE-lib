"""工作流用例（P1）：从计划版本生成草稿、保存、冻结、导出。

不变量：
- 定义与校验报告永远由服务端重算，客户端提交的 `input_hash`/`valid` 一律忽略；
- 保存与冻结都走 `revision` CAS，冲突返回 409；
- 只有 `config_complete` 的草稿才能冻结成只读版本；
- 冻结使用草稿版本号，同一版本重复冻结返回既有版本（幂等），不新增行。
"""

from __future__ import annotations

from uuid import uuid4

from sqlalchemy.orm import Session

from flowstudio_contracts import IssueCode, TaskProposal
from flowstudio_contracts.api import (
    CreateWorkflowDraftRequest,
    FreezeWorkflowRequest,
    ImportWorkflowRequest,
    RestoreWorkflowRequest,
    SuggestWorkflowPatchRequest,
    WorkflowDefinitionValidationRequest,
    WorkflowPatch,
    WorkflowPatchPreview,
    WorkflowDraft,
    WorkflowDraftWriteRequest,
    WorkflowExportBundle,
    WorkflowVersion,
)
from flowstudio_contracts.workflow_nodes import WorkflowDefinition

from ..config import load_settings
from ..domain.capabilities import configured_capabilities
from ..domain.executor_registry import executor_capabilities
from ..domain.workflow_compiler import compile_workflow
from ..domain.workflow_patch import patch_preview, replay_patch
from ..domain.workflow_validation import validate_workflow
from ..errors import make_issue, model_failure, not_found, revision_conflict, validation_failed
from ..persistence import repos
from ..providers.base import WorkflowPlanEngine


def _validate(session: Session, definition: WorkflowDefinition, requirement_ids: list[str]):
    settings = load_settings()
    executor = executor_capabilities(settings)
    return validate_workflow(
        definition,
        requirement_ids,
        capabilities=configured_capabilities(settings),
        executor_available=executor.supports(definition),
    )


def create_draft(
    session: Session, project_id: str, request: CreateWorkflowDraftRequest
) -> WorkflowDraft:
    """从已保存的计划版本机械编译；不改变原计划，也不猜 Agent/LLM。"""

    repos.get_project(session, project_id)
    plan_revision_id = str(request.plan_revision_id)
    plan = repos.hydrate_plan_revision(session, repos.get_plan_revision_row(session, plan_revision_id))
    spec_revision, spec_row = repos.get_spec_revision(session, str(plan.spec_revision_id))
    if spec_row.project_id != project_id:
        raise validation_failed(
            "计划版本引用的规格不属于该项目",
            [
                make_issue(
                    IssueCode.SOURCE_MISMATCH,
                    "/plan_revision_id",
                    "跨项目引用被拒绝",
                    "改用该项目下已保存的计划版本",
                )
            ],
        )

    requirement_ids = [item.id for item in spec_revision.content.requirements]
    definition = compile_workflow(
        TaskProposal(schema_version="1.0", tasks=list(plan.tasks), blocking_questions=[]),
        project_id=project_id,
        spec_revision_id=str(plan.spec_revision_id),
        plan_revision_id=plan_revision_id,
        workflow_type=request.workflow_type,
        max_inline_tasks=request.max_inline_tasks,
        max_module_tasks=request.max_module_tasks,
    )
    if repos.workflow_exists(session, str(definition.workflow_id)) or repos.workflow_for_plan(
        session, plan_revision_id, definition.workflow_type
    ):
        raise validation_failed(
            "同一计划版本已存在该类型的工作流草稿",
            [
                make_issue(
                    IssueCode.DUPLICATE_ID,
                    "/plan_revision_id",
                    f"工作流 {definition.workflow_id} 已存在",
                    "直接读取或保存既有草稿，不要重复生成",
                )
            ],
        )

    validation = _validate(session, definition, requirement_ids)
    if not validation.valid:
        raise validation_failed("编译出的工作流未通过结构校验", validation.errors)

    row = repos.create_workflow_row(
        session,
        workflow_id=str(definition.workflow_id),
        project_id=project_id,
        spec_revision_id=str(plan.spec_revision_id),
        plan_revision_id=plan_revision_id,
        workflow_type=definition.workflow_type,
        name=request.name,
        definition=definition,
        validation=validation,
        requirement_ids=requirement_ids,
    )
    return repos.workflow_draft_model(row)


def get_draft(session: Session, workflow_id: str) -> WorkflowDraft:
    return repos.get_workflow_draft(session, workflow_id)


def list_drafts(session: Session, project_id: str, limit: int, cursor: str | None):
    """列出项目下已有草稿；前端据此打开本机没有记录的草稿。"""

    return repos.list_workflow_drafts(session, project_id, limit, cursor)


def save_draft(
    session: Session, workflow_id: str, request: WorkflowDraftWriteRequest
) -> WorkflowDraft:
    row = repos.get_workflow_row(session, workflow_id)
    definition = request.definition
    if str(definition.workflow_id) != row.id:
        raise validation_failed(
            "定义的 workflow_id 与路径不一致",
            [
                make_issue(
                    IssueCode.SOURCE_MISMATCH,
                    "/definition/workflow_id",
                    "保存时不允许改变工作流身份",
                    "新建草稿请使用创建接口",
                )
            ],
        )
    if definition.workflow_type.value != row.workflow_type:
        raise validation_failed(
            "保存时不允许改变 workflow_type",
            [
                make_issue(
                    IssueCode.SOURCE_MISMATCH,
                    "/definition/workflow_type",
                    f"草稿类型为 {row.workflow_type}",
                    "保持工作流类型不变，或新建草稿",
                )
            ],
        )

    validation = _validate(session, definition, repos.workflow_requirement_ids(row))
    if not validation.valid:
        raise validation_failed("工作流未通过结构与配置校验", validation.errors)

    return repos.save_workflow_row(
        session,
        row,
        expected_revision=request.expected_revision,
        definition=definition,
        validation=validation,
    )


def _patch_context(session: Session, workflow_id: str, patch: WorkflowPatch):
    row = repos.get_workflow_row(session, workflow_id)
    draft = repos.workflow_draft_model(row)
    if str(patch.workflow_id) != workflow_id:
        raise validation_failed("补丁的 workflow_id 与路径不一致", [make_issue(
            IssueCode.SOURCE_MISMATCH, "/workflow_id", "补丁目标与路径不匹配", "使用当前草稿的 id",
        )])
    if draft.revision != patch.expected_revision:
        raise revision_conflict(row.revision)
    return row, draft


def preview_patch(
    session: Session, workflow_id: str, patch: WorkflowPatch
) -> WorkflowPatchPreview:
    """只读差异预览：CAS 过期也拒绝，避免拿旧版本做对比。"""
    row, draft = _patch_context(session, workflow_id, patch)
    return patch_preview(
        draft.definition,
        patch,
        repos.workflow_requirement_ids(row),
        draft.validation_report,
        configured_capabilities(),
    )


def apply_patch(session: Session, workflow_id: str, patch: WorkflowPatch) -> WorkflowDraft:
    """重放 → 全量校验 → 一次 CAS 写入；任何失败都不改库。"""
    row, draft = _patch_context(session, workflow_id, patch)
    result = replay_patch(
        draft.definition,
        patch,
        repos.workflow_requirement_ids(row),
        configured_capabilities(),
    )
    if result.issues:
        raise validation_failed("补丁包含失败操作，未写入", result.issues)
    if not result.validation.valid:
        raise validation_failed("补丁后的工作流未通过校验", result.validation.errors)
    return repos.save_workflow_row(
        session,
        row,
        expected_revision=patch.expected_revision,
        definition=result.definition,
        validation=result.validation,
    )


def suggest_patch(
    session: Session, workflow_id: str, request: SuggestWorkflowPatchRequest,
    engine: WorkflowPlanEngine,
) -> WorkflowPatch:
    """按自然语言反馈让模型产出操作序列；重放复核通过后返回可直接应用的补丁，不落库。"""
    row = repos.get_workflow_row(session, workflow_id)
    draft = repos.workflow_draft_model(row)
    outcome = engine.suggest_patch(
        definition=draft.definition, instruction=request.instruction, timeout_seconds=60,
    )
    if outcome.patch is None:
        error = outcome.error
        raise model_failure(error.message if error is not None else "模型未返回操作序列")
    patch = outcome.patch.model_copy(update={
        "workflow_id": draft.id,
        "expected_revision": draft.revision,
    })
    result = replay_patch(
        draft.definition,
        patch,
        repos.workflow_requirement_ids(row),
        configured_capabilities(),
    )
    failures = [*result.issues, *result.validation.errors]
    if failures:
        details = [f"{item.code.value}@{item.path}: {item.message}" for item in failures[:8]]
        raise model_failure("模型建议的操作序列未通过服务端复核：" + "；".join(details))
    return patch


def validate_definition(request: WorkflowDefinitionValidationRequest):
    """无状态校验：不读取数据库，也不写入任何状态。"""

    return validate_workflow(
        request.definition,
        request.requirement_ids,
        capabilities=configured_capabilities(),
        executor_available=False,
    )


def _import_scope(session: Session, project_id: str, definition: WorkflowDefinition):
    """导入时决定挂到哪个规格版本：优先沿用包内且属于该项目的规格，否则退回项目最新规格。"""

    spec_revision_id = str(definition.spec_revision_id) if definition.spec_revision_id else None
    if spec_revision_id is not None:
        found = repos.find_spec_revision(session, spec_revision_id)
        if found is not None and found[1].project_id == project_id:
            return spec_revision_id, [item.id for item in found[0].content.requirements]

    latest = repos.get_latest_spec_revision(session, project_id)
    if latest is None:
        return None, []
    return str(latest.id), [item.id for item in latest.content.requirements]


def import_draft(
    session: Session, project_id: str, request: ImportWorkflowRequest
) -> WorkflowDraft:
    """把外部 JSON 定义导入为新草稿：换新身份、重建绑定、全量重算，不信任包内报告。"""

    repos.get_project(session, project_id)
    spec_revision_id, requirement_ids = _import_scope(session, project_id, request.definition)
    payload = request.definition.model_dump(mode="json", by_alias=True)
    payload.update(
        {
            "workflow_id": str(uuid4()),
            "project_id": project_id,
            "spec_revision_id": spec_revision_id,
            "plan_revision_id": None,
            "revision": 0,
        }
    )
    definition = WorkflowDefinition.model_validate(payload)
    validation = _validate(session, definition, requirement_ids)
    if not validation.valid:
        raise validation_failed("导入的工作流未通过结构与配置校验", validation.errors)

    row = repos.create_workflow_row(
        session,
        workflow_id=str(definition.workflow_id),
        project_id=project_id,
        spec_revision_id=spec_revision_id,
        plan_revision_id=None,
        workflow_type=definition.workflow_type,
        name=request.name,
        definition=definition,
        validation=validation,
        requirement_ids=requirement_ids,
    )
    return repos.workflow_draft_model(row)


def restore_version(
    session: Session, workflow_id: str, request: RestoreWorkflowRequest
) -> WorkflowDraft:
    """用冻结版本覆盖草稿：走 revision CAS，落库前重新校验，版本本身保持只读。"""

    row = repos.get_workflow_row(session, workflow_id)
    version_row = repos.get_workflow_version_row(session, str(request.version_id))
    if version_row.workflow_id != row.id:
        raise not_found("该冻结版本不属于当前工作流")
    if row.revision != request.expected_revision:
        raise revision_conflict(row.revision)

    version = repos.workflow_version_model(version_row)
    if str(version.definition.workflow_id) != row.id:
        raise validation_failed(
            "冻结版本内的 workflow_id 与草稿不一致",
            [
                make_issue(
                    IssueCode.SOURCE_MISMATCH,
                    "/version/definition/workflow_id",
                    "版本内容与工作流身份不匹配",
                    "从该工作流自己的版本列表选择",
                )
            ],
        )
    definition = version.definition.model_copy(update={"revision": request.expected_revision + 1})
    validation = _validate(session, definition, repos.workflow_requirement_ids(row))
    if not validation.valid:
        raise validation_failed("该版本在当前校验规则下未通过，无法恢复", validation.errors)
    return repos.save_workflow_row(
        session,
        row,
        expected_revision=request.expected_revision,
        definition=definition,
        validation=validation,
    )


def freeze(session: Session, workflow_id: str, request: FreezeWorkflowRequest) -> WorkflowVersion:
    row = repos.get_workflow_row(session, workflow_id)
    if row.revision != request.expected_revision:
        raise revision_conflict(row.revision)

    draft = repos.workflow_draft_model(row)
    validation = _validate(session, draft.definition, repos.workflow_requirement_ids(row))
    if not validation.readiness.config_complete:
        raise validation_failed(
            "工作流结构或配置尚未完整，不能冻结",
            validation.errors
            or [
                make_issue(
                    IssueCode.INVALID_NODE_CONFIG,
                    "/nodes",
                    "配置未完整",
                    "补齐节点配置与绑定后再冻结",
                )
            ],
        )

    existing = repos.find_workflow_version(session, row.id, row.revision)
    if existing is not None:
        return repos.workflow_version_model(existing)
    return repos.insert_workflow_version(
        session,
        row,
        name=request.name,
        definition=draft.definition,
        validation=validation,
    )


def list_versions(session: Session, workflow_id: str, limit: int, cursor: str | None):
    return repos.list_workflow_versions(session, workflow_id, limit, cursor)


def get_version(session: Session, version_id: str) -> WorkflowVersion:
    return repos.get_workflow_version(session, version_id)


def export_bundle(session: Session, workflow_id: str) -> WorkflowExportBundle:
    return repos.workflow_export_bundle(repos.get_workflow_row(session, workflow_id))


__all__ = [
    "create_draft",
    "export_bundle",
    "freeze",
    "get_draft",
    "get_version",
    "import_draft",
    "list_versions",
    "not_found",
    "restore_version",
    "save_draft",
    "validate_definition",
]
