"""Control each stage with small offline replies and a JSON checkpoint."""

import asyncio
import json
import unittest

import pytest

import pm_support
from flowstudio_contracts import PlanningMode, RunFailureCode
from flowstudio_pm.analysis import analyze_spec
from flowstudio_pm.planner import ProposalKind, generate_validated_proposal
from flowstudio_pm.types import ProviderResponse
from test_planner import CANDIDATE, Clock, MODEL_LIMITS, SequenceProvider, USAGE


class Checkpoint:
    def __init__(self):
        self.data = None
        self.key = None

    def load(self, key):
        assert self.key is None or self.key == key
        return self.data

    def save(self, key, state):
        self.key = key
        self.data = json.loads(json.dumps(state))


def reply(payload, finish_reason="stop"):
    return ProviderResponse(json.dumps(payload, ensure_ascii=False), USAGE, finish_reason=finish_reason)


def task_outline():
    proposal = json.loads(CANDIDATE)
    tasks = proposal["tasks"]
    tasks[0]["source_requirement_ids"] = ["R-01", "R-02", "R-03", "NFR-01"]
    for task in tasks[1:]:
        task["source_requirement_ids"] = ["R-01"]
    names = ("task_id", "name", "stage", "category", "assigned_role", "priority",
             "dependencies", "deliverables", "acceptance_criteria", "source_requirement_ids")
    rows = [{"module_id": f"M{i}", "summary": task["description"], **{name: task[name] for name in names}}
            for i, task in enumerate(tasks)]
    return {"tasks": rows, "blocking_questions": []}, tasks[0]


async def run(provider, *, spec=None, config=None, checkpoint=None, estimate=100, clock=None):
    clock = clock or Clock()
    return await generate_validated_proposal(
        spec or pm_support.spec_revision(), config or pm_support.config(strategy="staged"),
        PlanningMode.REAL, provider, checkpoint=checkpoint,
        estimate_input_tokens=estimate if callable(estimate) else lambda _: estimate,
        monotonic=clock.monotonic, sleep=clock.sleep,
    )


class AdaptivePlanningTests(unittest.IsolatedAsyncioTestCase):
    async def test_configured_reviewer_is_used_after_direct_planning(self):
        provider = SequenceProvider(reply(json.loads(CANDIDATE)), reply({"issues": []}))
        config = pm_support.config(strategy="direct", roles={"reviewer": {}})
        result = await run(provider, config=config, checkpoint=Checkpoint())
        assert result.kind is ProposalKind.CANDIDATE
        assert [item.stage for item in result.diagnostics] == ["direct", "review"]

    async def test_configured_reviewer_cannot_be_skipped_on_exhaustion(self):
        outline, task = task_outline()
        provider = SequenceProvider(
            reply(outline), reply({}, "length"),
            reply({"schema_version": "1.0", "tasks": [task], "blocking_questions": []}),
        )
        config = pm_support.config(strategy="staged", roles={"reviewer": {}})
        result = await run(provider, config=config, checkpoint=Checkpoint())
        assert result.kind is ProposalKind.FAILED
        assert result.error.code is RunFailureCode.MODEL_BUDGET
        assert result.attempt_count == 3

    async def test_preflight_blocks_placeholders_without_model(self):
        original = pm_support.spec_revision().content.requirements[0].model_dump(mode="json")
        spec = pm_support.spec_revision(requirements=[{**original, "acceptance_criteria": ["待确认"]}])
        model = SequenceProvider()
        result = await run(model, spec=spec)
        assert result.kind is ProposalKind.NEEDS_INPUT
        assert "R-01" in result.proposal.blocking_questions[0]
        assert model.calls == []


    async def test_outline_refines_only_the_complex_task_and_fits_budget(self):
        outline, task = task_outline()
        changed = dict(task, description="先验证输入再保存记录，错误返回 422。")
        provider = SequenceProvider(reply(outline), reply({"schema_version": "1.0", "tasks": [changed], "blocking_questions": []}))
        checkpoint = Checkpoint()
        result = await run(provider, checkpoint=checkpoint)
        assert result.kind is ProposalKind.CANDIDATE
        assert result.graph_check.report.valid
        assert result.proposal.tasks[0].description == changed["description"]
        selected = json.loads(provider.calls[1]["messages"][1]["content"])
        assert selected["selected_task_ids"] == [task["task_id"]]
        assert selected["nearby_task_outputs"]
        assert result.diagnostics[0].reserved_tokens == provider.calls[0]["max_tokens"] + 100
        assert checkpoint.data["completed_stages"] == ["outline", "refine:1"]
        assert checkpoint.data["refined_batches"] == [[task["task_id"]]]
        analysis = analyze_spec(pm_support.spec_revision().content)
        assert analysis.complexity.high and analysis.complexity.reasons


    async def test_interrupted_refinement_keeps_outline_reservation_and_attempt_number(self):
        outline, task = task_outline()

        def cancel():
            raise asyncio.CancelledError()

        first = SequenceProvider(reply(outline), cancel)
        cp = Checkpoint()
        with pytest.raises(asyncio.CancelledError):
            await run(first, checkpoint=cp)
        assert cp.data["completed_stages"] == ["outline"]
        assert cp.data["attempt_count"] == 2
        assert cp.data["accounted_tokens"] == 15 + 4196
        assert cp.data["inflight_timeout"] == 60

        second = SequenceProvider(reply({"schema_version": "1.0", "tasks": [task], "blocking_questions": []}))
        result = await run(second, checkpoint=cp)
        assert result.kind is ProposalKind.CANDIDATE
        assert [item.index for item in result.diagnostics] == [1, 2, 3]
        assert result.diagnostics[1].error_code is RunFailureCode.PROCESS_INTERRUPTED
        assert json.loads(second.calls[0]["messages"][1]["content"])["stage"] == "refine"
        assert cp.data["elapsed_seconds"] >= 60


    async def test_direct_truncation_switches_to_outlined_recovery(self):
        outline, task = task_outline()
        # A small input takes the direct route. The provider's compact recovery outline is scoped to its one requirement.
        for row in outline["tasks"]:
            row["source_requirement_ids"] = ["R-01"]
        spec = pm_support.spec_revision()
        required = spec.content.requirements[0].model_dump(mode="json")
        small = pm_support.spec_revision(requirements=[required])
        provider = SequenceProvider(reply({}, "length"), reply(outline))
        result = await run(provider, spec=small, config=pm_support.config(), checkpoint=Checkpoint())
        assert result.kind is ProposalKind.CANDIDATE
        assert [item.stage for item in result.diagnostics][:2] == ["direct", "outline"]
        assert result.diagnostics[0].error_code is RunFailureCode.MODEL_TRUNCATED


    async def test_scope_rejects_rewrite_of_unselected_task(self):
        outline, task = task_outline()
        other_id = outline["tasks"][1]["task_id"]
        invalid = dict(task, task_id=other_id)
        provider = SequenceProvider(
            reply(outline), *[reply({"schema_version": "1.0", "tasks": [invalid], "blocking_questions": []})] * 2,
        )
        result = await run(provider)
        assert result.kind is ProposalKind.FAILED
        assert result.error.code is RunFailureCode.MODEL_SCHEMA
        assert all(item.stage == "refine" for item in result.diagnostics[1:])
        assert result.attempt_count == 3

    async def test_graph_repair_preserves_scope_and_stops_on_same_candidate(self):
        candidate = json.loads(CANDIDATE)
        target = candidate["tasks"][1]
        target["dependencies"].append("Missing")
        unchanged = {"schema_version": "1.0", "tasks": [target], "blocking_questions": []}
        provider = SequenceProvider(reply(candidate), reply(unchanged))
        result = await run(provider, config=pm_support.config(strategy="direct"), checkpoint=Checkpoint())
        assert result.graph_failure.value == "GRAPH_INVALID"
        assert result.attempt_count == 2
        scoped = json.loads(provider.calls[1]["messages"][1]["content"])
        assert scoped["selected_task_ids"] == [target["task_id"]]
        assert scoped["issues"][0]["code"] == "MISSING_DEPENDENCY"
        assert result.graph_check.proposal.tasks[0].description == candidate["tasks"][0]["description"]

    async def test_compact_outline_uses_full_frozen_requirements_for_refinement(self):
        outline, task = task_outline()
        original = pm_support.spec_revision()
        requirements = [item.model_dump(mode="json") for item in original.content.requirements]
        requirements[0]["text"] = "业务输入说明" * 45 + "保留字段限定条件"
        spec = pm_support.spec_revision(requirements=requirements, technical_constraints=["必须通过审计"])

        def estimate(messages):
            material = json.loads(messages[1]["content"])
            if material["stage"] == "outline" and "context_note" not in material:
                return 40_000
            return 100

        refined = {"schema_version": "1.0", "tasks": [task], "blocking_questions": []}
        provider = SequenceProvider(reply(outline), reply(refined))
        result = await run(provider, spec=spec, estimate=estimate)
        assert result.kind is ProposalKind.CANDIDATE
        first = json.loads(provider.calls[0]["messages"][1]["content"])
        second = json.loads(provider.calls[1]["messages"][1]["content"])
        assert "context_note" in first
        assert first["spec"]["technical_constraints"] == second["technical_constraints"] == ["必须通过审计"]
        assert len(first["spec"]["requirements"][0]["text"]) < len(second["requirements"][0]["text"])
        assert second["requirements"][0]["text"].endswith("保留字段限定条件")


    async def test_model_is_selected_by_stage_without_changing_graph_policy(self):
        outline, task = task_outline()

        class RolesProvider(SequenceProvider):
            def model_limits(self, model):
                assert model in {"test-model", "specialist", "review-model"}
                return MODEL_LIMITS

        provider = RolesProvider(
            reply(outline), reply({"schema_version": "1.0", "tasks": [task], "blocking_questions": []}),
            reply({"issues": []}),
        )
        config = pm_support.config(strategy="staged", roles={
            "refiner": {"model": "specialist", "capabilities": ["验收设计"]},
            "reviewer": {"model": "review-model"},
        })
        result = await run(provider, config=config)
        assert result.kind is ProposalKind.CANDIDATE
        assert [call["model"] for call in provider.calls] == ["test-model", "specialist", "review-model"]
        assert [attempt.stage for attempt in result.diagnostics] == ["outline", "refine", "review"]
