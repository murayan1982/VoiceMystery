"""Bound one generation request and its reviews without adopting a scenario."""

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from inspect import Parameter, signature
from pathlib import Path
from threading import Event
from typing import Literal
from uuid import uuid4

from bridge.provider_contract import LLMProvider, LLMRequest, LLMRole, ProviderResult
from game.generated_scenario_validation import GeneratedScenarioValidationError, diagnostic_code
from game.scenario_disclosure_review import DisclosureValidatedScenarioCandidate, validate_generated_disclosure
from game.scenario_generation import (
    MAX_CANDIDATE_BYTES, ScenarioGenerationError, ScenarioGenerationRequest, ValidationCategory,
    generate_scenario,
)
from game.scenario_reachability import ReachabilityRoute, find_required_clue_route
from game.scenario_validation import parse_validated_scenario, reference_diagnostic as safe_reference

MAX_ATTEMPTS = 4
MAX_REGENERATIONS = MAX_ATTEMPTS - 1
MAX_PROVIDER_CALLS = 16
_FIXED_CASE = Path(__file__).resolve().parents[1] / "scenarios" / "fixed" / "case_001.json"
_GENERATION_ERRORS = {
    "invalid_response_type": ValidationCategory.STRUCTURE,
    "response_too_large": ValidationCategory.STRUCTURE,
    "empty_response": ValidationCategory.STRUCTURE,
    "invalid_response_encoding": ValidationCategory.STRUCTURE,
    "provider_error": ValidationCategory.VALIDATION_UNAVAILABLE,
    "timeout": ValidationCategory.VALIDATION_UNAVAILABLE,
    "invalid_provider_result": ValidationCategory.VALIDATION_UNAVAILABLE,
}


@dataclass(frozen=True, slots=True)
class ScenarioGenerationOutcome:
    parent_request_id: str = field(repr=False)
    attempts: int
    generation_calls: int
    reviewer_calls: int
    failures: tuple[ValidationCategory, ...]

    @property
    def total_calls(self) -> int:
        return self.generation_calls + self.reviewer_calls


@dataclass(frozen=True, slots=True)
class GeneratedOutcome(ScenarioGenerationOutcome):
    kind: Literal["generated"] = field(default="generated", init=False)
    trial_request: ScenarioGenerationRequest = field(repr=False)
    candidate: DisclosureValidatedScenarioCandidate = field(repr=False)


@dataclass(frozen=True, slots=True)
class FallbackOutcome(ScenarioGenerationOutcome):
    kind: Literal["fallback"] = field(default="fallback", init=False)
    case_id: str = field(default="CASE-001", init=False)
    raw_json: bytes = field(repr=False)
    route: ReachabilityRoute = field(repr=False)
    notification_code: str = field(default="scenario_generation_fallback", init=False)
    notification_text: str = field(default="シナリオの生成に失敗したため、固定事件に切り替えます。", init=False)


def _check_cancelled(cancelled: Event | None) -> None:
    if cancelled is not None and cancelled.is_set():
        raise ScenarioGenerationError("cancelled")


@dataclass(slots=True)
class _Calls:
    generation: int = 0
    reviews: int = 0
    blocked: bool = False


_REVIEW_STAGES = ("semantic", "fairness", "disclosure")
_REVIEW_CATEGORIES = (ValidationCategory.SEMANTIC_CONSISTENCY, ValidationCategory.FAIRNESS,
                      ValidationCategory.DISCLOSURE)


@dataclass(slots=True)
class _Attempt:
    calls: _Calls
    cancelled: Event | None
    number: int
    observe: Callable | None
    generated: bool = False
    reviews: int = 0

    def record(self, stage, result, *, category=None, code=None, reviewer=None, action=None,
               json_diagnostic=None, semantic_diagnostic=None, reference_diagnostic=None):
        if self.observe is not None:
            try:
                details = {}
                if (stage, result, category, code, reviewer) == (
                        "references_assets_constraints", "fail", "references_assets_constraints",
                        "invalid_reference", None):
                    reference_diagnostic = safe_reference(reference_diagnostic)
                else:
                    reference_diagnostic = None
                if semantic_diagnostic is not None or reference_diagnostic is not None:
                    # Never retry a failed observer, including legacy callbacks.
                    try:
                        parameters = signature(self.observe).parameters
                    except (TypeError, ValueError):
                        parameters = {}
                    accepts_kwargs = any(p.kind is Parameter.VAR_KEYWORD for p in parameters.values())
                    for key, value in (("semantic_diagnostic", semantic_diagnostic),
                                       ("reference_diagnostic", reference_diagnostic)):
                        named = parameters.get(key)
                        if value is not None and (accepts_kwargs or (named is not None and named.kind in (
                                Parameter.KEYWORD_ONLY, Parameter.POSITIONAL_OR_KEYWORD))):
                            details[key] = value
                self.observe(trial=self.number, stage=stage, result=result, category=category,
                             code=code, reviewer=reviewer, action=action, json_diagnostic=json_diagnostic, **details)
            except Exception:
                # A failed diagnostic must never become a retryable provider failure.
                self.calls.blocked = True
                self.observe = None
                if self.cancelled is not None:
                    self.cancelled.set()
                    raise ScenarioGenerationError("cancelled") from None
                raise ScenarioGenerationError("generation_unavailable") from None

    def review_started(self):
        # The existing review chain only requests the next review after the preceding checks pass.
        if self.reviews == 0:
            for stage in ("generation", "structure", "references_assets_constraints", "reachability"):
                self.record(stage, "pass")
        else:
            self.record(_REVIEW_STAGES[self.reviews - 1], "pass", reviewer="accepted")

    def failed(self, error, category, action):
        if isinstance(error, ScenarioGenerationError):
            code = error.code if error.code in _GENERATION_ERRORS or error.code == "cancelled" else "generation_unavailable"
        else:
            code = diagnostic_code(error.code)
        stage = category.value if category is not None else "generation"
        reviewer = None
        if self.reviews:
            stage = _REVIEW_STAGES[self.reviews - 1]
            if code == "cancelled":
                reviewer = "cancelled"
            elif category in _REVIEW_CATEGORIES:
                reviewer = "rejected"
            else:
                reason = getattr(error, "review_result", None)
                if reason in ("uncertain", "invalid_json", "invalid_schema", "invalid_reference", "provider_error"):
                    reviewer = reason
        elif isinstance(error, ScenarioGenerationError):
            stage = "generation"
        elif category in (ValidationCategory.STRUCTURE, ValidationCategory.REFERENCES_ASSETS_CONSTRAINTS,
                          ValidationCategory.REACHABILITY):
            self.record("generation", "pass")
            if category is ValidationCategory.REACHABILITY:
                self.record("structure", "pass")
                self.record("references_assets_constraints", "pass")
        self.record(stage, "cancelled" if code == "cancelled" else "fail",
                    category=category.value if category is not None else None, code=code,
                    reviewer=reviewer, action=action,
                    json_diagnostic=getattr(error, "json_diagnostic", None) if code == "invalid_json" else None,
                    semantic_diagnostic=getattr(error, "semantic_diagnostic", None)
                    if stage == "semantic" and code == "semantic_inconsistency" else None,
                    reference_diagnostic=getattr(error, "reference_diagnostic", None))

    def forward(self, provider: LLMProvider, request: LLMRequest) -> ProviderResult[str]:
        _check_cancelled(self.cancelled)
        if not self.calls.blocked and self.calls.generation + self.calls.reviews < MAX_PROVIDER_CALLS:
            if request.role is LLMRole.SCENARIO_GENERATOR and not self.generated:
                self.generated = True
                self.calls.generation += 1
                return provider.generate(request)
            if request.role is LLMRole.SCENARIO_REVIEWER and self.generated and self.reviews < 3:
                self.review_started()
                self.reviews += 1
                self.calls.reviews += 1
                return provider.generate(request)
        # Stages translate provider exceptions, so latch violations across contexts.
        self.calls.blocked = True
        raise ScenarioGenerationError("generation_unavailable")


@dataclass(slots=True)
class _GuardedProvider:
    attempt: _Attempt
    provider: LLMProvider

    def generate(self, request: LLMRequest) -> ProviderResult[str]:
        return self.attempt.forward(self.provider, request)


def _fallback(
    parent_id: str, calls: _Calls, failures: tuple[ValidationCategory, ...], cancelled: Event | None,
) -> FallbackOutcome:
    _check_cancelled(cancelled)
    try:
        with _FIXED_CASE.open("rb") as stream:
            raw = stream.read(MAX_CANDIDATE_BYTES + 1)
        scenario = parse_validated_scenario(raw)
        if scenario["metadata"]["id"] != "CASE-001" or scenario["metadata"]["source"] != "fixed":
            raise ValueError
        route = find_required_clue_route(scenario)
    except Exception:
        _check_cancelled(cancelled)
        raise ScenarioGenerationError("fallback_unavailable") from None
    _check_cancelled(cancelled)
    return FallbackOutcome(parent_id, len(failures), calls.generation, calls.reviews, failures, raw, route)


def run_scenario_generation(
    request: ScenarioGenerationRequest,
    open_provider: Callable[[], AbstractContextManager[LLMProvider]],
    *,
    cancelled: Event | None = None,
    observe: Callable | None = None,
) -> ScenarioGenerationOutcome:
    """Run at most four attempts. The caller owns a fresh event per request."""
    _check_cancelled(cancelled)
    if type(request) is not ScenarioGenerationRequest or request.error_categories:
        raise ScenarioGenerationError("invalid_request")
    calls = _Calls()
    failures: list[ValidationCategory] = []
    for number in range(1, MAX_ATTEMPTS + 1):
        _check_cancelled(cancelled)
        attempt = _Attempt(calls, cancelled, number, observe)

        @contextmanager
        def guarded() -> Iterator[LLMProvider]:
            _check_cancelled(cancelled)
            with open_provider() as provider:
                yield _GuardedProvider(attempt, provider)

        try:
            trial = ScenarioGenerationRequest(
                f"trial-{uuid4()}", request.case_id, request.conditions, tuple(failures[-1:]),
            )
            candidate = generate_scenario(trial, guarded, cancelled=cancelled)
            _check_cancelled(cancelled)
            validated = validate_generated_disclosure(trial, candidate, guarded, cancelled=cancelled)
        except ScenarioGenerationError as error:
            if error.code == "cancelled":
                attempt.failed(error, None, "stop")
                raise
            failure = error
            category = _GENERATION_ERRORS.get(error.code)
        except GeneratedScenarioValidationError as error:
            failure = error
            category = error.category
        except Exception:
            _check_cancelled(cancelled)
            attempt.failed(ScenarioGenerationError("generation_unavailable"), None, "stop")
            raise ScenarioGenerationError("generation_unavailable") from None
        else:
            _check_cancelled(cancelled)
            if calls.blocked or validated.request_id != trial.request_id or validated.case_id != trial.case_id:
                raise ScenarioGenerationError("generation_unavailable")
            attempt.record("disclosure", "pass", reviewer="accepted", action="validated")
            result = GeneratedOutcome(
                request.request_id, number, calls.generation, calls.reviews, tuple(failures), trial, validated,
            )
            _check_cancelled(cancelled)
            return result

        if cancelled is not None and cancelled.is_set():
            attempt.failed(ScenarioGenerationError("cancelled"), None, "stop")
            _check_cancelled(cancelled)
        if calls.blocked or not isinstance(category, ValidationCategory):
            attempt.failed(failure, category, "stop")
            raise ScenarioGenerationError("generation_unavailable")
        attempt.failed(failure, category, "retry" if number < MAX_ATTEMPTS else "exhausted")
        failures.append(category)

    result = _fallback(request.request_id, calls, tuple(failures), cancelled)
    _check_cancelled(cancelled)
    return result
