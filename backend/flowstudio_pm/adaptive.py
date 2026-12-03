"""Run the adaptive PM stages within one resumable budget."""

from __future__ import annotations

import asyncio
import json
from dataclasses import asdict, replace
from typing import Any

from pydantic import ValidationError

from flowstudio_contracts import PlanningMode, RunFailureCode, TaskProposal, TokenUsage, canonical_json, sha256_hex
from flowstudio_contracts.constants import (
    MAX_BODY_BYTES, MAX_OUTPUT_TOKENS, MAX_PLANNING_ATTEMPTS, PLANNING_DEADLINE_SECONDS, TOKEN_RESERVE_PER_RUN,
)
from flowstudio_orchestration import OrchestrationLimitError

from .analysis import analyze_spec
from .budget import BudgetError, RunBudget, aggregate_usage
from .parser import ProposalError, decode_object, parse_proposal, with_blocking_questions
from .planner import (
    AttemptDiagnostic, GraphCheck, GraphFailure, GraphLimit, ProposalKind, ProposalResult,
    _BACKOFF_SECONDS, _PROVIDER_CODES, _RETRYABLE_PROVIDER_FAILURES, _message_bytes,
    _mode_matches, _response_hash, _run_error, _validate_candidate,
)
from .prompt import build_prompt
from .stages import (
    STAGED_PROMPT_VERSION, SemanticReview, build_outline_prompt, build_scoped_prompt,
    choose_batches, merge_scoped_tasks, parse_outline, role_model, role_profile,
)
from .types import ModelLimits, ProviderFailure, ProviderFailureKind


async def generate_adaptive_proposal(
    spec, config, mode, provider, *, fixture_id, monotonic, sleep, estimate_input_tokens, checkpoint,
) -> ProposalResult:
    run = _AdaptiveRun(spec, config, provider, monotonic, estimate_input_tokens, checkpoint)
    if not _mode_matches(provider, mode, fixture_id) or mode is not PlanningMode.REAL:
        return run.result(error=_run_error(RunFailureCode.INTERNAL_ERROR, "规划模式与 Provider 不匹配"))
    try:
        return await run.execute(sleep)
    except BudgetError as exc:
        run.save()
        return run.result(error=_run_error(exc.code, str(exc)))
    except (TypeError, ValueError, KeyError):
        return run.result(error=_run_error(RunFailureCode.INTERNAL_ERROR, "规划模型配置或检查点无效"))


def _diagnostic_from_data(data: dict) -> AttemptDiagnostic:
    values = dict(data)
    if values["actual_usage"] is not None:
        values["actual_usage"] = TokenUsage.model_validate(values["actual_usage"])
    if values["graph_limit"] is not None:
        values["graph_limit"] = GraphLimit(**values["graph_limit"])
    for field, enum in (
        ("error_code", RunFailureCode), ("provider_failure", ProviderFailureKind), ("graph_failure", GraphFailure),
    ):
        if values[field] is not None:
            values[field] = enum(values[field])
    return AttemptDiagnostic(**values)


def _diagnostic_data(diagnostic: AttemptDiagnostic) -> dict:
    data = asdict(diagnostic)
    if diagnostic.actual_usage is not None:
        data["actual_usage"] = diagnostic.actual_usage.model_dump(mode="json")
    return data


class _AdaptiveRun:
    def __init__(self, spec, config, provider, monotonic, estimate_input_tokens, checkpoint):
        self.spec = spec.model_copy(deep=True)
        self.config = config.model_copy(deep=True)
        self.provider = provider
        self.monotonic = monotonic
        self.estimate_input_tokens = estimate_input_tokens
        self.checkpoint = checkpoint
        self.analysis = analyze_spec(self.spec.content)
        self.requested = getattr(self.config, "strategy", "auto")
        self.strategy = ("staged" if self.analysis.complexity.high else "direct") if self.requested == "auto" else self.requested
        self.snapshot_key = sha256_hex({
            "spec": self.spec.model_dump(mode="json"),
            "config": self.config.model_dump(mode="json"),
            "prompt_version": STAGED_PROMPT_VERSION,
        })
        initial = {
            "stage": "outline" if self.strategy == "staged" else "direct",
            "strategy": str(self.strategy), "completed_stages": [], "attempts": [],
            "attempt_count": 0, "accounted_tokens": 0, "elapsed_seconds": 0.0,
            "inflight_timeout": 0.0, "repair_fingerprints": [],
            "complexity_score": self.analysis.complexity.score,
            "complexity_reasons": list(self.analysis.complexity.reasons),
        }
        self.state: dict[str, Any] = (checkpoint.load(self.snapshot_key) if checkpoint else None) or initial
        self.budget = RunBudget(
            monotonic, dynamic_output=True,
            elapsed_before_start=float(self.state["elapsed_seconds"]) + float(self.state["inflight_timeout"]),
        )
        self.budget.attempt_count = self.state["attempt_count"]
        self.budget.accounted_tokens = self.state["accounted_tokens"]
        self.attempts = [_diagnostic_from_data(item) for item in self.state["attempts"]]
        self.graph_check: GraphCheck | None = None
        self.latest_report_check: GraphCheck | None = None

    def save(self, *, inflight_timeout: float = 0.0) -> None:
        if self.checkpoint is None:
            return
        self.state.update(
            attempts=[_diagnostic_data(item) for item in self.attempts],
            attempt_count=self.budget.attempt_count, accounted_tokens=self.budget.accounted_tokens,
            elapsed_seconds=PLANNING_DEADLINE_SECONDS - self.budget.remaining_seconds,
            inflight_timeout=inflight_timeout,
        )
        self.checkpoint.save(self.snapshot_key, self.state)

    def result(self, *, proposal=None, error=None, graph_failure=None) -> ProposalResult:
        kind = (ProposalKind.FAILED if proposal is None else
                ProposalKind.NEEDS_INPUT if proposal.is_blocked else ProposalKind.CANDIDATE)
        return ProposalResult(
            kind=kind, mode=PlanningMode.REAL, fixture_id=None, proposal=proposal, error=error,
            usage=aggregate_usage([item.actual_usage for item in self.attempts]),
            diagnostics=tuple(self.attempts), graph_failure=graph_failure,
            graph_check=self.graph_check, latest_report_check=self.latest_report_check,
        )

    def validate(self, proposal: TaskProposal, *, check_deadline: bool = True):
        try:
            report = _validate_candidate(proposal, self.spec, self.config)
        except OrchestrationLimitError as exc:
            limit = GraphLimit(exc.limit, exc.actual)
            self.graph_check = GraphCheck(self.budget.attempt_count, proposal, limit=limit)
            return GraphFailure.LIMIT
        except Exception:
            return GraphFailure.VALIDATOR_ERROR
        if check_deadline:
            self.budget.check_deadline()
        self.graph_check = self.latest_report_check = GraphCheck(self.budget.attempt_count, proposal, report=report)
        return GraphFailure.INVALID if report.errors else None

    def _candidate(self) -> TaskProposal:
        return TaskProposal.model_validate(self.state["candidate"])

    def _complete_stage(self, name: str) -> None:
        if name not in self.state["completed_stages"]:
            self.state["completed_stages"].append(name)
        self.state.pop("feedback", None)

    def _finish(self, proposal: TaskProposal) -> ProposalResult:
        self.state["candidate"] = proposal.model_dump(mode="json")
        self.state["stage"] = "complete"
        self.save()
        return self.result(proposal=proposal)

    def _prompt(self, stage: str):
        if stage == "outline":
            options = (self.spec, self.config, self.analysis.complexity, self.state.get("feedback"))
            prompt = build_outline_prompt(*options)
            window = self.provider.model_limits(role_model(self.config, stage)).context_tokens
            available = min(window, TOKEN_RESERVE_PER_RUN - self.budget.accounted_tokens)
            if self.estimate_input_tokens(prompt.messages) > available - 4096:
                return build_outline_prompt(*options, compact=True)
            return prompt
        if stage == "direct":
            prompt = build_prompt(self.spec, self.config, validate_graph=True)
            feedback = self.state.get("feedback")
            if feedback:
                data = json.loads(prompt.material)
                data["repair"] = feedback
                return replace(prompt, material=canonical_json(data))
            return prompt
        return build_scoped_prompt(
            self.spec, self.config, self._candidate().tasks, self.state["scope"], stage,
            self.latest_report_check.report.errors if stage == "repair" and self.latest_report_check else [],
            self.state.get("feedback"),
        )

    async def _call(self, stage, prompt):
        model = role_model(self.config, stage)
        limits = self.provider.model_limits(model)
        if not isinstance(limits, ModelLimits):
            raise ValueError("invalid provider limits")
        messages = prompt.messages
        if _message_bytes(messages) > MAX_BODY_BYTES:
            raise BudgetError(RunFailureCode.MODEL_BUDGET, "规划输入超出消息大小上限")
        estimate = self.estimate_input_tokens(messages)
        preferred = {"outline": 4096, "refine": 4096, "repair": 4096, "review": 1536}.get(stage, MAX_OUTPUT_TOKENS)
        remaining = TOKEN_RESERVE_PER_RUN - self.budget.accounted_tokens
        output = min(preferred, limits.max_output_tokens, limits.context_tokens - estimate, remaining - estimate)
        if output < 256:
            raise BudgetError(RunFailureCode.MODEL_BUDGET, "剩余预算或模型窗口不足以生成当前阶段")
        reserved, timeout = self.budget.reserve(estimate, output, limits)
        diagnostic = AttemptDiagnostic(
            index=self.budget.attempt_count, prompt_version=prompt.version, prompt_hash=prompt.hash,
            response_hash=None, provider_request_id=None, finish_reason=None, elapsed_seconds=timeout,
            reserved_tokens=reserved, accounted_tokens=reserved, actual_usage=None, usage_unknown=True,
            error_code=RunFailureCode.PROCESS_INTERRUPTED, provider_failure=None, stage=stage, model=model,
        )
        self.attempts.append(diagnostic)
        self.save(inflight_timeout=timeout)
        started = self.monotonic()
        response = failure = error = None
        limit = asyncio.timeout(timeout)
        try:
            async with limit:
                response = await self.provider.complete_json(
                    messages=messages, model=model, max_tokens=output, timeout_seconds=timeout,
                )
        except ProviderFailure as exc:
            failure = exc
        except TimeoutError:
            failure = ProviderFailure(ProviderFailureKind.TIMEOUT)
        except Exception:
            error = _run_error(RunFailureCode.INTERNAL_ERROR, "模型 Provider 调用异常")
        reply = response if response is not None else failure
        elapsed = self.monotonic() - started
        request_id = reply.request_id if reply is not None else None
        usage = reply.usage if reply is not None else None
        accounted, unknown = self.budget.settle(reserved, usage)
        if elapsed >= timeout or limit.expired():
            error = _run_error(RunFailureCode.MODEL_TIMEOUT, "模型请求已达到单次截止时间", request_id)
        elif failure is not None:
            error = _run_error(_PROVIDER_CODES[failure.kind], str(failure), request_id)
        self.attempts[-1] = replace(
            diagnostic, response_hash=_response_hash(reply), provider_request_id=request_id,
            finish_reason=reply.finish_reason if reply is not None else None, elapsed_seconds=elapsed,
            accounted_tokens=accounted, actual_usage=usage, usage_unknown=unknown,
            error_code=error.code if error else None, provider_failure=failure.kind if failure else None,
        )
        return response, failure, error

    def _next_refinement(self, proposal: TaskProposal) -> bool:
        batches = self.state.get("batches", [])
        if batches:
            self.state.update(stage="refine", scope=batches.pop(0))
            return True
        reviewer = role_profile(self.config, "review")
        if reviewer and not self.state.get("reviewed"):
            self.state.update(stage="review", scope=[item.task_id for item in proposal.tasks[:6]])
            if not self.budget.has_attempts:
                raise BudgetError(RunFailureCode.MODEL_BUDGET, "剩余调用次数不足以完成已配置的语义审查")
            return True
        return False

    def _review_findings(self, response) -> str | None:
        review = SemanticReview.model_validate(decode_object(response))
        by_id = {item.task_id: item for item in self._candidate().tasks}
        scope = set(self.state["scope"])
        if any(
            item.task_id not in scope or item.requirement_id not in by_id[item.task_id].source_requirement_ids
            for item in review.issues
        ):
            raise ProposalError(RunFailureCode.MODEL_SCHEMA, "评审意见必须关联本轮可见的任务和需求")
        if review.issues:
            # 只保留受限 ID 便于诊断，模型理由不进入公共运行日志。
            return "语义审查发现需求或交付缺口：" + "、".join(
                f"{item.task_id}/{item.requirement_id}" for item in review.issues
            )
        return None

    def _repair_graph(self, stage, proposal, response, failure) -> bool:
        if failure is not GraphFailure.INVALID or not self.budget.has_attempts:
            return False
        assert self.latest_report_check is not None and self.latest_report_check.report is not None
        issues = self.latest_report_check.report.errors
        fingerprint = sha256_hex({
            "candidate": proposal.model_dump(mode="json"),
            "issues": [(issue.code.value, issue.path, issue.task_ids) for issue in issues],
        })
        seen = self.state["repair_fingerprints"]
        if fingerprint in seen:
            return False
        seen.append(fingerprint)
        known = {item.task_id for item in proposal.tasks}
        scoped = [set(issue.task_ids) & known for issue in issues]
        scope = set().union(*scoped)
        if stage == "refine" and not scope.issubset(self.state["scope"]):
            return False
        if stage == "repair" and not scope.issubset(self.state["scope"]):
            return False
        if stage != "outline" and all(scoped) and 0 < len(scope) <= 6:
            self.state.update(
                stage="repair", scope=sorted(scope), candidate=proposal.model_dump(mode="json"),
                feedback="修复图校验：" + "、".join(f"{item.code.value}{item.path}" for item in issues[:8]),
            )
            return True
        if stage == "direct":
            repair = build_prompt(self.spec, self.config, validate_graph=True).with_graph_repair(response, issues)
            self.state["feedback"] = json.loads(repair.material)["repair"]
            return True
        if stage == "outline":
            self.state["feedback"] = "修复骨架校验：" + "、".join(f"{item.code.value}{item.path}" for item in issues[:8])
            return True
        return False

    async def execute(self, sleep):
        policy = self.config.policy
        if policy and any(value == [] for value in (policy.allowed_stages, policy.allowed_roles, policy.allowed_categories)):
            self.save()
            return self.result(error=_run_error(
                RunFailureCode.POLICY_UNSATISFIABLE, "阶段、角色和类别的允许集合均应留空限制或至少包含一项",
            ))
        if self.analysis.blocking_questions:
            return self._finish(TaskProposal(schema_version="1.0", tasks=[], blocking_questions=list(self.analysis.blocking_questions)))
        if self.state["stage"] == "complete":
            proposal = self._candidate()
            failure = None if proposal.is_blocked else self.validate(proposal, check_deadline=False)
            return self.result(graph_failure=failure) if failure else self.result(proposal=proposal)
        while True:
            stage = self.state["stage"]
            if stage == "repair" and self.latest_report_check is None:
                self.validate(self._candidate())
            prompt = self._prompt(stage)
            try:
                response, failure, error = await self._call(stage, prompt)
            except BudgetError as exc:
                if (exc.code is RunFailureCode.MODEL_BUDGET and stage == "direct"
                        and self.requested == "auto" and not self.attempts):
                    self.state.update(strategy="staged", stage="outline")
                    self.save()
                    continue
                raise
            try:
                self.budget.check_deadline()
                self.budget.check_accounted_tokens()
            except BudgetError as exc:
                self.attempts[-1] = replace(self.attempts[-1], error_code=exc.code)
                self.save()
                return self.result(error=_run_error(exc.code, str(exc)))
            if error:
                self.save()
                if (failure is not None and failure.kind in _RETRYABLE_PROVIDER_FAILURES
                        and self.budget.has_attempts and not self.state.get("transport_retried")):
                    self.state["transport_retried"] = True
                    self.save()
                    if self.budget.remaining_seconds <= _BACKOFF_SECONDS:
                        return self.result(error=_run_error(RunFailureCode.MODEL_TIMEOUT, "剩余时间不足以重试模型请求"))
                    try:
                        async with asyncio.timeout(self.budget.remaining_seconds):
                            await sleep(_BACKOFF_SECONDS)
                    except TimeoutError:
                        return self.result(error=_run_error(RunFailureCode.MODEL_TIMEOUT, "等待重试达到总截止时间"))
                    continue
                return self.result(error=error)
            if response is None:
                self.save()
                return self.result(error=_run_error(RunFailureCode.INTERNAL_ERROR, "模型未返回有效响应"))
            try:
                if stage == "outline":
                    proposal, modules = parse_outline(response)
                elif stage in {"repair", "refine"}:
                    proposal = merge_scoped_tasks(
                        self._candidate().tasks, self.state["scope"], response, preserve_links=stage == "refine",
                    )
                elif stage == "review":
                    problem = self._review_findings(response)
                    if problem:
                        raise ProposalError(RunFailureCode.MODEL_SCHEMA, problem)
                    self.state["reviewed"] = True
                    self._complete_stage("review")
                    proposal = self._candidate()
                    graph_failure = self.validate(proposal)
                    if graph_failure:
                        self.save()
                        return self.result(graph_failure=graph_failure)
                    return self._finish(proposal)
                else:
                    proposal = with_blocking_questions(parse_proposal(response))
                if proposal.is_blocked:
                    self._complete_stage(stage)
                    return self._finish(proposal)
                graph_failure = self.validate(proposal)
            except (ProposalError, ValidationError) as exc:
                code = exc.code if isinstance(exc, ProposalError) else RunFailureCode.MODEL_SCHEMA
                self.attempts[-1] = replace(self.attempts[-1], error_code=code)
                fingerprint = sha256_hex({
                    "stage": stage, "scope": self.state.get("scope"), "code": code.value,
                    "response_hash": self.attempts[-1].response_hash,
                })
                seen = self.state["repair_fingerprints"]
                if self.budget.has_attempts and stage != "review" and fingerprint not in seen:
                    seen.append(fingerprint)
                    if stage == "direct" and code is RunFailureCode.MODEL_TRUNCATED and self.requested != "direct":
                        self.state.update(strategy="staged", stage="outline")
                        self.state.pop("feedback", None)
                    elif stage == "direct":
                        repaired = build_prompt(self.spec, self.config, validate_graph=True).with_repair(response, exc)
                        self.state["feedback"] = json.loads(repaired.material)["repair"]
                    else:
                        self.state["feedback"] = str(exc) if isinstance(exc, ProposalError) else "检查本阶段的 JSON Schema"
                        if stage == "refine" and code is RunFailureCode.MODEL_TRUNCATED and len(self.state["scope"]) > 1:
                            scope = self.state["scope"]
                            middle = (len(scope) + 1) // 2
                            self.state["scope"] = scope[:middle]
                            self.state.setdefault("deferred_task_ids", []).extend(scope[middle:])
                    self.save()
                    continue
                self.save()
                return self.result(error=_run_error(
                    code, str(exc) if isinstance(exc, ProposalError) else "阶段输出不符合结构约定",
                ))
            if graph_failure:
                self.attempts[-1] = replace(
                    self.attempts[-1], graph_failure=graph_failure,
                    graph_limit=self.graph_check.limit if graph_failure is GraphFailure.LIMIT else None,
                )
                if self._repair_graph(stage, proposal, response, graph_failure):
                    self.save()
                    continue
                self.save()
                return self.result(graph_failure=graph_failure)

            self.state["candidate"] = proposal.model_dump(mode="json")
            completed = stage
            if stage == "refine":
                refined = self.state.setdefault("refined_batches", [])
                refined.append(self.state["scope"])
                completed = f"refine:{len(refined)}"
            self._complete_stage(completed)
            if stage == "outline":
                # 显式配置审查者时先预留一次调用，以便完成同一预算内的独立审查。
                reserve_review = int(role_profile(self.config, "review") is not None)
                self.state["batches"] = choose_batches(self.spec, proposal.tasks, modules,
                                                       MAX_PLANNING_ATTEMPTS - self.budget.attempt_count - reserve_review)
            if self._next_refinement(proposal):
                self.save()
            else:
                return self._finish(proposal)
