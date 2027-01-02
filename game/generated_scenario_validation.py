"""Validate generated candidates before later reviews or game adoption."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from game.scenario_generation import (
    ScenarioGenerationRequest, UnvalidatedScenarioCandidate, ValidationCategory,
)
from game.scenario_reachability import (
    ReachabilityRoute, ScenarioReachabilityError, find_required_clue_route,
)
from game.scenario_schema import DEDUCTION_FIELDS, JsonValue, ScenarioSchemaError
from game.scenario_validation import ScenarioValidationError, parse_validated_scenario, reference_diagnostic

_STRUCTURE_CODES = frozenset({
    "size_limit", "invalid_encoding", "invalid_json", "duplicate_key",
    "unsupported_version", "invalid_structure",
})
_REFERENCE_CODES = frozenset({
    "invalid_reference", "invalid_vocabulary", "invalid_testimony", "unregistered_asset",
    "invalid_evidence", "case_id_mismatch", "invalid_generated_source", "invalid_generated_world",
    "invalid_generated_characters", "invalid_initial_clues", "generation_condition_mismatch",
})
_REACHABILITY_CODES = frozenset({
    "unreachable_cycle", "unreachable_required_clue",
    "single_intent_route_required", "unreachable_required_clue_turn_limit",
})


class GeneratedScenarioValidationError(ValueError):
    """A fixed validation code and its category, without candidate content."""

    def __init__(self, code: str, category: ValidationCategory, *, review_result: str | None = None) -> None:
        self.review_result = review_result
        self.json_diagnostic = None
        self.semantic_diagnostic = None
        self.reference_diagnostic = None
        self.code = code
        self.category = category
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class StructurallyValidatedScenarioCandidate:
    """Validated source bytes, with no shared mutable data or game state."""

    request_id: str = field(repr=False)
    case_id: str
    raw_json: bytes = field(repr=False)

    def scenario_data(self) -> dict[str, JsonValue]:
        """Return an independent, validated structure reconstructed from the source."""
        return _parse(self.raw_json)


@dataclass(frozen=True, slots=True)
class ReachabilityValidatedScenarioCandidate:
    """Internal route evidence, without authority to adopt a scenario."""

    request_id: str = field(repr=False)
    case_id: str
    raw_json: bytes = field(repr=False)
    route: ReachabilityRoute = field(repr=False)

    def scenario_data(self) -> dict[str, JsonValue]:
        """Reconstruct independent data without certifying reachability."""
        return _parse(self.raw_json)


def diagnostic_code(code: str) -> str:
    """Only emit known codes, even if an injected validator supplies arbitrary text."""
    if code in _STRUCTURE_CODES | _REFERENCE_CODES | _REACHABILITY_CODES or code in {
        "invalid_generation_request", "invalid_generation_candidate", "request_mismatch",
        "semantic_inconsistency", "fairness_violation", "scenario_disclosure_violation", "validation_unavailable",
    }:
        return code
    return "validation_unavailable"


def _failure(code: str) -> GeneratedScenarioValidationError:
    if code in _STRUCTURE_CODES:
        category = ValidationCategory.STRUCTURE
    elif code in _REFERENCE_CODES:
        category = ValidationCategory.REFERENCES_ASSETS_CONSTRAINTS
    elif code in _REACHABILITY_CODES:
        category = ValidationCategory.REACHABILITY
    else:
        category = ValidationCategory.VALIDATION_UNAVAILABLE
    return GeneratedScenarioValidationError(code, category)


def _parse(raw_json: bytes) -> dict[str, JsonValue]:
    try:
        return parse_validated_scenario(raw_json)
    except (ScenarioSchemaError, ScenarioValidationError) as error:
        failure = _failure(error.code)
        if isinstance(error, ScenarioSchemaError):
            failure.json_diagnostic = error.json_diagnostic
        elif error.code == "invalid_reference":
            failure.reference_diagnostic = reference_diagnostic(error.reference_diagnostic)
        raise failure from None
    except Exception:
        raise _failure("validation_unavailable") from None


def _validate_generated_constraints(scenario: dict[str, Any], case_id: str) -> None:
    metadata = scenario["metadata"]
    if metadata["id"] != case_id:
        raise _failure("case_id_mismatch")
    if metadata["source"] != "generated":
        raise _failure("invalid_generated_source")
    world = scenario["world"]
    if (world["setting"], world["location"], world["background_asset_id"]) != (
        "屋敷", "書斎", "bg_manor_study",
    ):
        raise _failure("invalid_generated_world")

    characters = scenario["characters"]
    # The common schema guarantees one interactive character with a registered portrait.
    npc = next(person for person in characters if person["interactive"])
    if (len(characters) < 2
            or (npc["id"], npc["name"], npc["portrait_asset_id"]) != (
                "elena", "エレナ", "portrait_elena_normal",
            )
            or any("portrait_asset_id" in person for person in characters if not person["interactive"])):
        raise _failure("invalid_generated_characters")

    initial_clues = {
        rule["target_clue_id"] for rule in scenario["disclosure_rules"]
        if rule["conditions"] == {"type": "initial"}
    }
    if not 0 < len(initial_clues) < len(scenario["clues"]):
        raise _failure("invalid_initial_clues")


def _validate_conditions(scenario: dict[str, Any], conditions: Mapping[str, str]) -> None:
    if not conditions:
        return
    truth = scenario["truth"]
    names = {
        "missing_item": scenario["world"]["missing_item"],
        "actor": next(person["name"] for person in scenario["characters"] if person["id"] == truth["actor_id"]),
    }
    for field_name in DEDUCTION_FIELDS[1:]:
        names[field_name] = next(
            option["label"] for option in scenario["deduction_vocabulary"][field_name]
            if option["id"] == truth[f"{field_name}_id"]
        )
    if any(names[key] != value for key, value in conditions.items()):
        raise _failure("generation_condition_mismatch")


def validate_generated_scenario(
    request: ScenarioGenerationRequest,
    candidate: UnvalidatedScenarioCandidate,
) -> StructurallyValidatedScenarioCandidate:
    """Validate one candidate against its originating request without adopting it."""
    if type(request) is not ScenarioGenerationRequest:
        raise _failure("invalid_generation_request")
    if type(candidate) is not UnvalidatedScenarioCandidate or type(candidate.raw_json) is not bytes:
        raise _failure("invalid_generation_candidate")
    if candidate.request_id != request.request_id or candidate.case_id != request.case_id:
        raise _failure("request_mismatch")

    scenario = _parse(candidate.raw_json)
    _validate_generated_constraints(scenario, request.case_id)
    _validate_conditions(scenario, request.conditions)
    return StructurallyValidatedScenarioCandidate(request.request_id, request.case_id, candidate.raw_json)


def validate_generated_reachability(
    request: ScenarioGenerationRequest,
    candidate: UnvalidatedScenarioCandidate,
) -> ReachabilityValidatedScenarioCandidate:
    """Validate the original candidate before searching for a single-intent route."""
    try:
        validated = validate_generated_scenario(request, candidate)
        route = find_required_clue_route(validated.scenario_data())
        return ReachabilityValidatedScenarioCandidate(
            validated.request_id, validated.case_id, validated.raw_json, route,
        )
    except GeneratedScenarioValidationError:
        raise
    except ScenarioReachabilityError as error:
        raise _failure(error.code) from None
    except Exception:
        raise _failure("validation_unavailable") from None
