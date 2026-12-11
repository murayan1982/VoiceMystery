"""Select disclosure candidates from the confirmed state at turn start."""

from collections.abc import Mapping
from typing import Any

from game.clue_state import ClueState

__all__ = ["DisclosureRuleError", "select_disclosure_candidates"]


class DisclosureRuleError(ValueError):
    code = "invalid_intent_ids"

    def __init__(self) -> None:
        super().__init__("The disclosure intent IDs are invalid.")


def _matches(
    condition: Mapping[str, Any], acquired: frozenset[str], intents: frozenset[str],
) -> bool:
    if "all" in condition:
        return all(_matches(child, acquired, intents) for child in condition["all"])
    if "any" in condition:
        return any(_matches(child, acquired, intents) for child in condition["any"])
    if condition["type"] == "clue_discovered":
        return condition["clue_id"] in acquired
    if condition["type"] == "intent_matches":
        return not intents.isdisjoint(condition["intent_ids"])
    # Initial rules are handled when the session is prepared.
    return False


def select_disclosure_candidates(
    scenario: Mapping[str, Any], clue_state: ClueState, intent_ids: tuple[str, ...],
) -> tuple[str, ...]:
    """Return new candidate IDs in scenario order without registering them."""
    allowed = {intent["id"] for intent in scenario["intents"]}
    if (not isinstance(intent_ids, tuple) or len(intent_ids) > 4
            or any(type(intent_id) is not str or intent_id not in allowed for intent_id in intent_ids)
            or len(set(intent_ids)) != len(intent_ids)):
        raise DisclosureRuleError()

    acquired = clue_state.discovered_clue_ids
    intents = frozenset(intent_ids)
    candidates = {
        rule["target_clue_id"] for rule in scenario["disclosure_rules"]
        if rule["target_clue_id"] not in acquired and _matches(rule["conditions"], acquired, intents)
    }
    return tuple(clue["id"] for clue in scenario["clues"] if clue["id"] in candidates)
