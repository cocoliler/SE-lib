"""执行交接用例（P5）：只登记交给第三方的动作，不执行、不改冻结版本。

交接前复核：冻结版本可执行、定义与 `input_hash` 一致、必需输入齐全、
数据绑定可解析。同一版本 + 同一输入只接受一次（返回既有回执）。
"""

from __future__ import annotations

from uuid import uuid4

from sqlalchemy.orm import Session

from flowstudio_contracts.api import ExecutionReceipt, ExecutionRequest
from flowstudio_contracts.base import sha256_hex
from flowstudio_contracts.codes import ErrorCode, IssueCode

from ..domain.execution_bindings import UnresolvedReference, check_runtime_bindings
from ..errors import ApiError, make_issue, validation_failed
from ..persistence import repos


def _ready_or_fail(version) -> None:
    if version.validation_report.readiness.execution_ready:
        return
    warnings = {item.code.value for item in version.validation_report.warnings}
    reason = "该冻结版本未标记 execution_ready"
    if "EXECUTOR_NOT_WIRED" in warnings:
        reason += "（执行器未接线或不支持其中声明的节点类型）"
    raise validation_failed(reason, [make_issue(
        IssueCode.EXECUTION_NOT_READY, "/version_id", reason,
        "先接入执行器注册表支持的节点类型，并重新冻结版本",
    )])


def handoff(session: Session, request: ExecutionRequest) -> ExecutionReceipt:
    version_id = str(request.version_id)
    version_row = repos.get_workflow_version_row(session, version_id)
    version = repos.workflow_version_model(version_row)
    _ready_or_fail(version)

    recomputed = sha256_hex(version.definition.model_dump(mode="json", by_alias=True))
    if recomputed != str(version.input_hash):
        raise validation_failed("冻结版本的 input_hash 与定义不一致", [make_issue(
            IssueCode.SOURCE_MISMATCH, "/version_id", "冻结版本已被篡改，拒绝交接",
            "从备份恢复冻结版本，不要直接修改版本行",
        )])

    try:
        check_runtime_bindings(version.definition, request.inputs)
    except UnresolvedReference as failure:
        raise ApiError(
            422,
            ErrorCode.UNRESOLVED_REFERENCE,
            failure.message,
            [make_issue(IssueCode.INVALID_BINDING, failure.path, failure.message,
                        "补齐输入或修正数据绑定引用")],
        ) from failure
    missing = [
        str(item.id) for item in version.definition.inputs
        if item.required and str(item.id) not in request.inputs
    ]
    if missing:
        raise validation_failed("缺少必需的执行输入", [make_issue(
            IssueCode.MISSING_INPUT, "/inputs", f"未提供输入：{', '.join(missing)}",
            "补齐工作流声明的全部 required 输入",
        )])

    input_hash = sha256_hex(request.inputs)
    existing = repos.get_execution_handoff(session, version_id, input_hash)
    if existing is not None:
        return repos.execution_receipt_model(existing)

    return repos.insert_execution_handoff(
        session,
        version=version,
        input_hash=input_hash,
        run_id=str(uuid4()),  # 交接关联 id；本仓库不负责真正运行
        request=request,
    )


def list_handoffs(session: Session, version_id: str, limit: int, cursor: str | None):
    return repos.list_execution_handoffs(session, version_id, limit, cursor)
