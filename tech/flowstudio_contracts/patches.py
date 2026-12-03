"""任务补丁、预览和应用请求的共享契约。"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field

from .base import BodyText, Identifier, Sha256Hex, StrictModel, Uuid, enum_value, text
from .constants import MAX_CONFIRMED_ASSUMPTIONS, MAX_PLAN_REVISION_NAME
from .planning import PlanningMode, TokenUsage
from .tasks import Task
from .validation import ValidationReport


class TaskPatchOperation(StrictModel):
    op: Literal["replace", "add"]
    task: Task


class TaskPatch(StrictModel):
    schema_version: Literal["1.0"]
    base_plan_revision_id: Uuid
    base_hash: Sha256Hex
    spec_revision_id: Uuid
    target_task_id: Identifier
    operations: Annotated[list[TaskPatchOperation], Field(min_length=1, max_length=5)]
    reason: BodyText


class TaskPatchPreviewRequest(StrictModel):
    base_hash: Sha256Hex
    target_task_id: Identifier
    instructions: BodyText
    mode: enum_value(PlanningMode)
    model: text(1, 120) | None = None


class TaskPatchPreview(StrictModel):
    patch: TaskPatch
    validation_report: ValidationReport
    affected_task_ids: list[Identifier]
    usage: TokenUsage | None = None


class ApplyTaskPatchRequest(StrictModel):
    patch: TaskPatch
    name: text(1, MAX_PLAN_REVISION_NAME) | None = None
    confirmed_assumption_ids: Annotated[list[Identifier], Field(max_length=MAX_CONFIRMED_ASSUMPTIONS)]
