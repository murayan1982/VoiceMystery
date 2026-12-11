"""Project the scenario materials permitted for a prepared investigation reply."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from game.clue_state import ClueState

__all__ = ["PreparedInvestigation", "finalize_reply_text", "project_investigation_evidence"]


@dataclass(frozen=True, slots=True)
class PreparedInvestigation:
    session_id: str
    base_state_version: int
    question: str = field(repr=False)
    reply_text: str = field(repr=False)
    candidate_clue_ids: tuple[str, ...]


def finalize_reply_text(evidence: dict, validated_reply: str) -> str:
    """Use the canonical text of newly disclosed clues in scenario order."""
    candidates = evidence["candidates"]["clues"]
    return "\n\n".join(clue["canonical_evidence"] for clue in candidates) if candidates else validated_reply


def project_investigation_evidence(
    scenario: Mapping[str, Any], clue_state: ClueState, candidate_clue_ids: tuple[str, ...],
) -> dict:
    """Select only direct references, giving confirmed evidence priority for shared material."""
    acquired = clue_state.discovered_clue_ids
    sections = ("confirmed", acquired), ("candidates", set(candidate_clue_ids) - acquired)
    supplied_facts: set[str] = set()
    supplied_testimonies: set[str] = set()
    evidence = {}

    for name, selected_ids in sections:
        clues = [clue for clue in scenario["clues"] if clue["id"] in selected_ids]
        fact_ids = {fact_id for clue in clues for fact_id in clue["fact_ids"]} - supplied_facts
        testimony_ids = {testimony_id for clue in clues for testimony_id in clue["testimony_ids"]} - supplied_testimonies
        evidence[name] = {
            "clues": [{key: clue[key] for key in ("id", "title", "canonical_evidence")} for clue in clues],
            "facts": [
                {key: fact[key] for key in ("id", "canonical_text")}
                for fact in scenario["facts"] if fact["id"] in fact_ids
            ],
            "testimonies": [
                {key: testimony[key] for key in ("id", "speaker_id", "canonical_text")}
                for testimony in scenario["testimonies"] if testimony["id"] in testimony_ids
            ],
        }
        supplied_facts.update(fact_ids)
        supplied_testimonies.update(testimony_ids)

    return evidence
