"""Project the scenario materials permitted for a prepared investigation reply."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from game.clue_state import ClueState

__all__ = [
    "CITATION_LIMIT", "INSUFFICIENT_MATERIALS_REPLY", "PreparedInvestigation", "ReplySelection",
    "finalize_reply_text", "project_investigation_evidence",
]

# Even five maximum-length citations with speaker labels fit inside the existing 5,008-character IPC reply limit.
CITATION_LIMIT = 5
INSUFFICIENT_MATERIALS_REPLY = "その質問にお答えできる資料が足りません。"


@dataclass(frozen=True, slots=True)
class PreparedInvestigation:
    session_id: str
    base_state_version: int
    question: str = field(repr=False)
    reply_text: str = field(repr=False)
    candidate_clue_ids: tuple[str, ...]
    interaction_style: str | None = None


@dataclass(frozen=True, slots=True)
class ReplySelection:
    fact_ids: frozenset[str]
    testimony_ids: frozenset[str]


def finalize_reply_text(evidence: dict, selection: ReplySelection) -> str:
    """Render text from engine-owned material, in the order supplied by the scenario."""
    candidates = evidence["candidates"]["clues"]
    if candidates:
        return "\n\n".join(clue["canonical_evidence"] for clue in candidates)

    confirmed = evidence["confirmed"]
    lines = [fact["canonical_text"] for fact in confirmed["facts"] if fact["id"] in selection.fact_ids]
    lines.extend(
        f'{testimony["speaker_name"]}の証言「{testimony["canonical_text"]}」'
        for testimony in confirmed["testimonies"] if testimony["id"] in selection.testimony_ids
    )
    return "\n\n".join(lines) if lines else INSUFFICIENT_MATERIALS_REPLY


def project_investigation_evidence(
    scenario: Mapping[str, Any], clue_state: ClueState, candidate_clue_ids: tuple[str, ...],
) -> dict:
    """Select only direct references, giving confirmed evidence priority for shared material."""
    acquired = clue_state.discovered_clue_ids
    sections = ("confirmed", acquired), ("candidates", set(candidate_clue_ids) - acquired)
    supplied_facts: set[str] = set()
    supplied_testimonies: set[str] = set()
    evidence = {}

    speaker_names = {person["id"]: person["name"] for person in scenario["characters"]}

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
                {**{key: testimony[key] for key in ("id", "speaker_id", "canonical_text")},
                 "speaker_name": speaker_names[testimony["speaker_id"]]}
                for testimony in scenario["testimonies"] if testimony["id"] in testimony_ids
            ],
        }
        supplied_facts.update(fact_ids)
        supplied_testimonies.update(testimony_ids)

    return evidence
