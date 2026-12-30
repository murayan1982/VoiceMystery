"""Search positive, persistent clue rules using the game's turn operations."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from itertools import combinations
from typing import Any

from game.clue_state import ClueState, register_clues
from game.disclosure_rules import select_disclosure_candidates


@dataclass(frozen=True, slots=True)
class ReachabilityStep:
    intent_ids: tuple[str, ...] = field(repr=False)
    clue_ids: tuple[str, ...] = field(repr=False)


@dataclass(frozen=True, slots=True)
class ReachabilityRoute:
    initial_clue_ids: tuple[str, ...] = field(repr=False)
    steps: tuple[ReachabilityStep, ...] = field(repr=False)


class ScenarioReachabilityError(ValueError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _advance(
    scenario: Mapping[str, Any],
    state: ClueState,
    actions: Iterable[tuple[str, ...]],
    steps: list[ReachabilityStep],
) -> ClueState:
    for intent_ids in actions:
        clues = select_disclosure_candidates(scenario, state, intent_ids)
        if not clues:
            continue
        updated = register_clues(scenario, state, clues)
        if not state.discovered_clue_ids < updated.discovered_clue_ids:
            raise RuntimeError("validation_unavailable")
        steps.append(ReachabilityStep(intent_ids, clues))
        return updated
    return state


def find_required_clue_route(scenario: Mapping[str, Any]) -> ReachabilityRoute:
    """Search validated data, restarting in declaration order after each turn."""
    required = {clue["id"] for clue in scenario["clues"] if clue["required"]}
    initial = {
        rule["target_clue_id"] for rule in scenario["disclosure_rules"]
        if rule["conditions"] == {"type": "initial"}
    }
    initial_ids = tuple(clue["id"] for clue in scenario["clues"] if clue["id"] in initial)
    state = register_clues(scenario, ClueState(), initial_ids)
    intents = tuple(intent["id"] for intent in scenario["intents"])
    steps: list[ReachabilityStep] = []

    # Positive conditions and permanent acquisitions make every productive turn safe.
    # Adding distinct intents cannot disable a smaller action, so only the widest
    # combinations are needed after the single-intent closure stops growing.
    for width in dict.fromkeys((1, min(4, len(intents)))):
        while not required.issubset(state.discovered_clue_ids):
            updated = _advance(scenario, state, combinations(intents, width), steps)
            if updated is state:
                break
            state = updated
        else:
            if width == 1:
                return ReachabilityRoute(initial_ids, tuple(steps))
            raise ScenarioReachabilityError("single_intent_route_required")
    raise ScenarioReachabilityError("unreachable_required_clue_turn_limit")
