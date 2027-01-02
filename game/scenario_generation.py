"""Generate one unadopted scenario candidate through an injected text provider."""

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from enum import StrEnum
import re
from threading import Event
from types import MappingProxyType
import unicodedata

from bridge.provider_contract import LLMProvider, LLMRequest, LLMRole, ProviderResult, ResultStatus
from game.scenario_generation_prompt import build_generation_prompt

MAX_CANDIDATE_BYTES = 131_072  # Scenario schema v1.0 input limit.
_CONDITION_LIMITS = {
    "missing_item": 120,
    "actor": 60,
    "method": 100,
    "motive": 100,
    "location": 100,
}


class ValidationCategory(StrEnum):
    STRUCTURE = "structure"
    REFERENCES_ASSETS_CONSTRAINTS = "references_assets_constraints"
    REACHABILITY = "reachability"
    SEMANTIC_CONSISTENCY = "semantic_consistency"
    FAIRNESS = "fairness"
    DISCLOSURE = "disclosure"
    VALIDATION_UNAVAILABLE = "validation_unavailable"


class ScenarioGenerationError(ValueError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True, init=False)
class ScenarioGenerationRequest:
    request_id: str = field(repr=False)
    case_id: str
    conditions: Mapping[str, str] = field(repr=False)
    error_categories: tuple[ValidationCategory, ...]

    def __init__(
        self,
        request_id: str,
        case_id: str,
        conditions: Mapping[str, str] | None = None,
        error_categories: tuple[ValidationCategory, ...] = (),
    ) -> None:
        if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", request_id):
            raise ScenarioGenerationError("invalid_request_id")
        if (not isinstance(case_id, str) or not re.fullmatch(r"CASE-[0-9]{3}", case_id)
                or case_id in ("CASE-000", "CASE-001")):
            raise ScenarioGenerationError("invalid_case_id")
        copied_conditions = _copy_conditions(conditions)
        if (not isinstance(error_categories, tuple)
                or len(error_categories) > len(ValidationCategory)
                or any(not isinstance(item, ValidationCategory) for item in error_categories)
                or len(set(error_categories)) != len(error_categories)):
            raise ScenarioGenerationError("invalid_error_categories")

        object.__setattr__(self, "request_id", request_id)
        object.__setattr__(self, "case_id", case_id)
        object.__setattr__(self, "conditions", MappingProxyType(copied_conditions))
        object.__setattr__(self, "error_categories", tuple(sorted(error_categories)))


def _copy_conditions(conditions: Mapping[str, str] | None) -> dict[str, str]:
    if conditions is None:
        return {}
    if not isinstance(conditions, Mapping) or len(conditions) > len(_CONDITION_LIMITS):
        raise ScenarioGenerationError("invalid_conditions")
    copied = dict(conditions)
    for key, value in copied.items():
        if (not isinstance(key, str) or key not in _CONDITION_LIMITS
                or not isinstance(value, str) or not 1 <= len(value) <= _CONDITION_LIMITS[key]
                or not value.strip() or any(unicodedata.category(ch) in ("Cc", "Cs") for ch in value)):
            raise ScenarioGenerationError("invalid_conditions")
    return copied


@dataclass(frozen=True, slots=True)
class UnvalidatedScenarioCandidate:
    """Original UTF-8 response bytes for the next validation stage."""

    request_id: str = field(repr=False)
    case_id: str
    raw_json: bytes = field(repr=False)


def _ensure_active(cancelled: Event | None) -> None:
    if cancelled is not None and cancelled.is_set():
        raise ScenarioGenerationError("cancelled")


def _response_bytes(result: ProviderResult[str] | None, request_id: str) -> bytes:
    if not isinstance(result, ProviderResult) or result.request_id != request_id:
        raise ScenarioGenerationError("invalid_provider_result")
    if result.status is not ResultStatus.SUCCESS:
        raise ScenarioGenerationError(result.status.value)
    raw = result.value
    if not isinstance(raw, str):
        raise ScenarioGenerationError("invalid_response_type")
    # A Unicode code point needs at least one UTF-8 byte.
    if len(raw) > MAX_CANDIDATE_BYTES:
        raise ScenarioGenerationError("response_too_large")
    if not raw.strip():
        raise ScenarioGenerationError("empty_response")
    try:
        data = raw.encode("utf-8")
    except UnicodeEncodeError:
        raise ScenarioGenerationError("invalid_response_encoding") from None
    if len(data) > MAX_CANDIDATE_BYTES:
        raise ScenarioGenerationError("response_too_large")
    return data


def generate_scenario(
    request: ScenarioGenerationRequest,
    open_provider: Callable[[], AbstractContextManager[LLMProvider]],
    *,
    cancelled: Event | None = None,
) -> UnvalidatedScenarioCandidate:
    """Own one provider context. The caller supplies a fresh event and sets it on cancellation."""
    if not isinstance(request, ScenarioGenerationRequest):
        raise ScenarioGenerationError("invalid_request")
    _ensure_active(cancelled)
    llm_request = LLMRequest(
        request.request_id, LLMRole.SCENARIO_GENERATOR,
        build_generation_prompt(request.case_id, request.conditions, request.error_categories),
        case_id=request.case_id,
    )
    data = generate_bytes(llm_request, open_provider, cancelled)
    return UnvalidatedScenarioCandidate(request.request_id, request.case_id, data)


def generate_bytes(llm_request, open_provider, cancelled):
    """Use the same correlated response and cancellation checks for both generator contracts."""
    _ensure_active(cancelled)
    result = None
    try:
        with open_provider() as provider:
            if cancelled is None or not cancelled.is_set():
                result = provider.generate(llm_request)
    except Exception:
        _ensure_active(cancelled)
        raise ScenarioGenerationError("provider_error") from None
    _ensure_active(cancelled)
    data = _response_bytes(result, llm_request.request_id)
    _ensure_active(cancelled)
    return data
