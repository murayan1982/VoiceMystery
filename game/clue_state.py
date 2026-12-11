"""Record acquired clues and linked testimony IDs without modifying the scenario."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

__all__ = ["ClueState", "ClueStateError", "register_clues"]


class ClueStateError(ValueError):
    code = "invalid_clue_id"

    def __init__(self) -> None:
        super().__init__("The clue registration batch contains an invalid ID.")


@dataclass(frozen=True, slots=True)
class ClueState:
    discovered_clue_ids: frozenset[str] = frozenset()
    revealed_testimony_ids: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        object.__setattr__(self, "discovered_clue_ids", frozenset(self.discovered_clue_ids))
        object.__setattr__(self, "revealed_testimony_ids", frozenset(self.revealed_testimony_ids))


def register_clues(
    scenario: Mapping[str, Any], current: ClueState, clue_ids: tuple[str, ...],
) -> ClueState:
    """Validate the entire internal batch before adding any clues or linked testimonies."""
    if not isinstance(clue_ids, tuple):
        raise ClueStateError()
    if not clue_ids:
        return current

    testimony_by_clue = {clue["id"]: clue["testimony_ids"] for clue in scenario["clues"]}
    if any(type(clue_id) is not str or clue_id not in testimony_by_clue for clue_id in clue_ids):
        raise ClueStateError()

    registered = frozenset(clue_ids)
    testimony_ids = frozenset(testimony_id for clue_id in registered for testimony_id in testimony_by_clue[clue_id])
    return ClueState(current.discovered_clue_ids | registered, current.revealed_testimony_ids | testimony_ids)
