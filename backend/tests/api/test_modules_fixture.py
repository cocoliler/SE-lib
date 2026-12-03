"""modules-basic fixture 与抽象规格的绑定校验。

fixture 只服务 TEST 模式的结构联调：模块产出必须与粗任务交付物一致，
粗任务必须覆盖规格中的必需需求，且能通过确定性编排。
"""

from __future__ import annotations

import json
from pathlib import Path

from api_support import spec_content
from flowstudio_contracts import (
    DesignSpecContent,
    ModuleOutlinePayload,
    TaskProposal,
    check_outline_shape,
)
from flowstudio_orchestration import build_plan

FIXTURE_PATH = Path(__file__).resolve().parents[2] / "fixtures" / "modules-basic.json"


def load_fixture() -> dict:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def outline_parts() -> tuple[ModuleOutlinePayload, TaskProposal]:
    payload = ModuleOutlinePayload.model_validate(load_fixture())
    proposal = TaskProposal.model_validate(
        {
            "schema_version": payload.schema_version,
            "tasks": payload.tasks,
            "blocking_questions": payload.blocking_questions,
        }
    )
    return payload, proposal


def test_modules_fixture_matches_module_contract() -> None:
    payload, proposal = outline_parts()
    assert payload.modules, "modules-basic 至少需要一个模块"
    assert check_outline_shape(payload.modules, proposal.tasks) == []


def test_modules_fixture_requirement_ids_exist_in_spec() -> None:
    payload, proposal = outline_parts()
    spec_ids = {item["id"] for item in spec_content()["requirements"]}
    referenced = {
        requirement_id
        for module in payload.modules
        for requirement_id in module.requirement_ids
    } | {
        requirement_id
        for task in proposal.tasks
        for requirement_id in task.source_requirement_ids
    }
    assert referenced <= spec_ids, f"引用了规格中不存在的需求：{sorted(referenced - spec_ids)}"


def test_modules_fixture_builds_valid_coarse_plan() -> None:
    _, proposal = outline_parts()
    spec = DesignSpecContent.model_validate(spec_content())
    build = build_plan(proposal.tasks, spec, None)
    assert build.validation_report.valid, [
        (issue.code, issue.path, issue.message) for issue in build.validation_report.errors
    ]
    assert all(task.module_id for task in proposal.tasks)
