"""Validate references and clue reachability after scenario schema validation."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

from game import scenario_assets
from game.scenario_schema import JsonValue, load_scenario, parse_scenario

__all__ = ["ScenarioValidationError", "load_validated_scenario", "parse_validated_scenario"]

_MESSAGES = {
    "invalid_reference": "A scenario reference is unresolved.",
    "invalid_vocabulary": "Scenario deduction vocabulary is inconsistent.",
    "invalid_testimony": "Scenario testimony contradictions are inconsistent.",
    "unregistered_asset": "A scenario asset is not registered for its kind.",
    "invalid_evidence": "Scenario deduction evidence must reference a required clue.",
    "unreachable_cycle": "Scenario clue dependencies contain an unreachable cycle.",
    "unreachable_required_clue": "A required scenario clue is unreachable.",
}

# Nested types are established by scenario_schema before these helpers run.
type _Object = dict[str, Any]


_REFERENCE_DIAGNOSTICS = frozenset({
    "actor", "speaker", "contradiction_fact", "clue_fact", "clue_testimony",
    "disclosure_target", "condition_clue", "condition_intent",
})


def reference_diagnostic(value):
    return value if type(value) is str and value in _REFERENCE_DIAGNOSTICS else None


class ScenarioValidationError(ValueError):
    """A reference, local rule, or reachability check failed."""

    def __init__(self, code: str, *, reference=None) -> None:
        self.reference_diagnostic = reference_diagnostic(reference) if code == "invalid_reference" else None
        self.code = code
        super().__init__(_MESSAGES[code])


def load_validated_scenario(path: Path) -> dict[str, JsonValue]:
    """Read and validate a scenario from the caller's chosen path."""
    return _validate_scenario(load_scenario(path))


def parse_validated_scenario(data: bytes) -> dict[str, JsonValue]:
    """Parse and validate in-memory scenario data."""
    return _validate_scenario(parse_scenario(data))


def _condition_leaves(condition: _Object) -> Iterator[_Object]:
    if "type" in condition:
        yield condition
        return
    children = condition["all"] if "all" in condition else condition["any"]
    for child in children:
        yield from _condition_leaves(child)


def _validate_references(scenario: _Object, required_clues: set[str]) -> None:
    characters = {item["id"] for item in scenario["characters"]}
    facts = {item["id"] for item in scenario["facts"]}
    testimonies = {item["id"] for item in scenario["testimonies"]}
    clues = {item["id"] for item in scenario["clues"]}
    intents = {item["id"] for item in scenario["intents"]}
    truth = scenario["truth"]
    if truth["actor_id"] not in characters:
        raise ScenarioValidationError("invalid_reference", reference="actor")

    vocabulary = {
        category: {candidate["id"] for candidate in candidates}
        for category, candidates in scenario["deduction_vocabulary"].items()
    }
    if vocabulary["actor"] != characters or any(
        truth[f"{category}_id"] not in candidates for category, candidates in vocabulary.items()
    ):
        raise ScenarioValidationError("invalid_vocabulary")

    for testimony in scenario["testimonies"]:
        contradictions = testimony["contradicts_fact_ids"]
        if testimony["speaker_id"] not in characters:
            raise ScenarioValidationError("invalid_reference", reference="speaker")
        if not facts.issuperset(contradictions):
            raise ScenarioValidationError("invalid_reference", reference="contradiction_fact")
        expects_contradictions = testimony["truthfulness"] != "true"
        if bool(contradictions) != expects_contradictions:
            raise ScenarioValidationError("invalid_testimony")

    for clue in scenario["clues"]:
        if not facts.issuperset(clue["fact_ids"]):
            raise ScenarioValidationError("invalid_reference", reference="clue_fact")
        if not testimonies.issuperset(clue["testimony_ids"]):
            raise ScenarioValidationError("invalid_reference", reference="clue_testimony")

    for rule in scenario["disclosure_rules"]:
        if rule["target_clue_id"] not in clues:
            raise ScenarioValidationError("invalid_reference", reference="disclosure_target")
        for leaf in _condition_leaves(rule["conditions"]):
            if leaf["type"] == "clue_discovered" and leaf["clue_id"] not in clues:
                raise ScenarioValidationError("invalid_reference", reference="condition_clue")
            if leaf["type"] == "intent_matches" and not intents.issuperset(leaf["intent_ids"]):
                raise ScenarioValidationError("invalid_reference", reference="condition_intent")

    for deduction in scenario["deduction_rules"].values():
        if not required_clues.issuperset(deduction["evidence_clue_ids"]):
            raise ScenarioValidationError("invalid_evidence")


def _validate_assets(scenario: _Object) -> None:
    if scenario["world"]["background_asset_id"] not in scenario_assets.BACKGROUND_ASSET_IDS:
        raise ScenarioValidationError("unregistered_asset")
    for character in scenario["characters"]:
        if "portrait_asset_id" in character:
            if character["portrait_asset_id"] not in scenario_assets.PORTRAIT_ASSET_IDS:
                raise ScenarioValidationError("unregistered_asset")


def _unmet_clues(condition: _Object, acquired: set[str]) -> set[str]:
    """Return remaining dependencies, or an empty set for a satisfied condition."""
    if "all" in condition:
        return set().union(*(_unmet_clues(child, acquired) for child in condition["all"]))
    if "any" in condition:
        alternatives = [_unmet_clues(child, acquired) for child in condition["any"]]
        return set().union(*alternatives) if all(alternatives) else set()
    if condition["type"] == "clue_discovered":
        return {condition["clue_id"]} - acquired
    # Initial conditions and all defined intents are available in this analysis.
    return set()


def _clue_rounds(rules: list[_Object]) -> Iterator[set[str]]:
    acquired = {
        rule["target_clue_id"] for rule in rules if rule["conditions"].get("type") == "initial"
    }
    yield acquired.copy()
    while True:
        new_clues = {
            rule["target_clue_id"] for rule in rules
            if rule["target_clue_id"] not in acquired
            and not _unmet_clues(rule["conditions"], acquired)
        }
        if not new_clues:
            return
        acquired.update(new_clues)
        yield new_clues


def _has_cycle(dependencies: dict[str, set[str]]) -> bool:
    active: set[str] = set()
    complete: set[str] = set()

    def visit(clue: str) -> bool:
        if clue in active:
            return True
        if clue in complete:
            return False
        active.add(clue)
        if any(visit(dependency) for dependency in dependencies[clue]):
            return True
        active.remove(clue)
        complete.add(clue)
        return False

    return any(visit(clue) for clue in dependencies)


def _validate_reachability(scenario: _Object, required_clues: set[str]) -> None:
    rules = scenario["disclosure_rules"]
    acquired = set().union(*_clue_rounds(rules))
    dependencies = {clue["id"]: set() for clue in scenario["clues"] if clue["id"] not in acquired}
    for rule in rules:
        target = rule["target_clue_id"]
        if target in dependencies:
            dependencies[target].update(_unmet_clues(rule["conditions"], acquired))

    if _has_cycle(dependencies):
        raise ScenarioValidationError("unreachable_cycle")
    if required_clues - acquired:
        raise ScenarioValidationError("unreachable_required_clue")


def _validate_scenario(scenario: _Object) -> dict[str, JsonValue]:
    required_clues = {clue["id"] for clue in scenario["clues"] if clue["required"]}
    _validate_references(scenario, required_clues)
    _validate_assets(scenario)
    _validate_reachability(scenario, required_clues)
    return scenario
