"""Own one in-memory game session and project its public state."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from hashlib import sha256
import json
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from game.clue_state import ClueState, register_clues
from game.disclosure_rules import select_disclosure_candidates
from game.investigation_context import PreparedInvestigation, project_investigation_evidence
from game.scenario_schema import JsonValue
from game.scenario_validation import load_validated_scenario

if TYPE_CHECKING:
    from bridge.text_conversation import TextConversation

__all__ = ["GameSessionError", "GameSessionManager"]

type _Phase = Literal["BRIEFING", "INVESTIGATING", "CLOSED"]
# The scenario schema establishes the shape of these nested mappings.
type _FrozenObject = Mapping[str, Any]
type _FrozenValue = str | int | bool | _FrozenObject | tuple[_FrozenValue, ...]

_MESSAGES = {
    "invalid_request": "The history cursor is invalid.",
    "session_mismatch": "The game session is not active.",
    "state_conflict": "The expected game state version does not match.",
    "invalid_phase": "The operation is unavailable in the current game phase.",
}
_HISTORY_PAGE_SIZE = 20


class GameSessionError(ValueError):
    """The operation could not be applied to the active session."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(_MESSAGES[code])


@dataclass(frozen=True, slots=True)
class _Session:
    session_id: str
    scenario: _FrozenObject
    scenario_digest: str
    clue_state: ClueState
    phase: _Phase = "BRIEFING"
    state_version: int = 0
    turn_count: int = 0
    conversation_history: tuple[tuple[str, str], ...] = ()
    deduction_result: None = None


def _freeze_object(value: dict[str, JsonValue]) -> _FrozenObject:
    return MappingProxyType({key: _freeze(item) for key, item in value.items()})


def _freeze(value: JsonValue) -> _FrozenValue:
    if isinstance(value, dict):
        return _freeze_object(value)
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


def _prepare_session(data: dict[str, JsonValue]) -> _Session:
    canonical_json = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    scenario = _freeze_object(data)
    initial_clues = tuple(
        rule["target_clue_id"] for rule in scenario["disclosure_rules"]
        if rule["conditions"].get("type") == "initial"
    )
    return _Session(
        session_id=str(uuid4()),
        scenario=scenario,
        scenario_digest=sha256(canonical_json.encode("utf-8")).hexdigest(),
        clue_state=register_clues(scenario, ClueState(), initial_clues),
    )


def _public_state(session: _Session) -> dict[str, JsonValue]:
    scenario = session.scenario
    metadata = scenario["metadata"]
    world = scenario["world"]
    character = next(person for person in scenario["characters"] if person["interactive"])
    clues: list[JsonValue] = []
    if session.phase == "INVESTIGATING":
        clues = [
            {key: clue[key] for key in ("id", "title", "canonical_evidence")}
            for clue in scenario["clues"] if clue["id"] in session.clue_state.discovered_clue_ids
        ]
    return {
        "session_id": session.session_id,
        "scenario_id": metadata["id"],
        "phase": session.phase,
        "state_version": session.state_version,
        "turn_count": session.turn_count,
        "title": metadata["title"],
        "public_overview": scenario["public_overview"],
        "location": world["location"],
        "background_asset_id": world["background_asset_id"],
        "character": {key: character[key] for key in ("id", "name", "role", "portrait_asset_id")},
        "clues": clues,
    }


def _intent_vocabulary(session: _Session) -> tuple[dict[str, str], ...]:
    return tuple(
        {key: intent[key] for key in ("id", "label", "description")}
        for intent in session.scenario["intents"]
    )


class GameSessionManager:
    """Manage a single active session for a caller that serializes operations."""

    def __init__(self) -> None:
        self._session: _Session | None = None

    def new_game(self, path: Path) -> dict[str, JsonValue]:
        """Adopt a new session only after validation and preparation succeed."""
        session = _prepare_session(load_validated_scenario(path))
        snapshot = _public_state(session)
        self._session = session
        return snapshot

    def start_investigation(self, session_id: str, expected_state_version: int) -> dict[str, JsonValue]:
        """Advance a briefing once and make the initial clues public."""
        current = self._require_transition(session_id, expected_state_version, ("BRIEFING",))
        session = replace(current, phase="INVESTIGATING", state_version=current.state_version + 1)
        snapshot = _public_state(session)
        self._session = session
        return snapshot

    def get_state(self, session_id: str) -> dict[str, JsonValue]:
        """Return a fresh public snapshot of the active session."""
        return _public_state(self._require_session(session_id))

    def get_intent_vocabulary(self, session_id: str) -> tuple[dict[str, str], ...]:
        """Project the neutral intent vocabulary for this session's analyzer."""
        return _intent_vocabulary(self._require_session(session_id))

    def get_history(
        self, session_id: str, expected_state_version: int, before_turn: int | None = None,
    ) -> dict[str, JsonValue | None]:
        """Read a page of confirmed turns, with an exclusive cursor for older turns."""
        session = self._require_transition(session_id, expected_state_version, ("INVESTIGATING",))
        history = session.conversation_history
        end = len(history)
        if before_turn is not None:
            if type(before_turn) is not int or not 1 <= before_turn <= end:
                raise GameSessionError("invalid_request")
            end = before_turn - 1

        start = max(0, end - _HISTORY_PAGE_SIZE)
        return {
            "entries": [
                {"turn": turn, "question": question, "reply": reply}
                for turn, (question, reply) in enumerate(history[start:end], start + 1)
            ],
            "next_before_turn": start + 1 if start else None,
        }

    def investigate(
        self, session_id: str, expected_state_version: int, question: str,
        respond: Callable[[dict[str, JsonValue], str], str],
    ) -> tuple[dict[str, JsonValue], str]:
        """Commit one question and validated reply against the original session version."""
        current = self._require_transition(session_id, expected_state_version, ("INVESTIGATING",))
        reply = respond(_public_state(current), question)
        current = self._require_transition(session_id, expected_state_version, ("INVESTIGATING",))
        session = replace(
            current,
            state_version=current.state_version + 1,
            turn_count=current.turn_count + 1,
            conversation_history=(*current.conversation_history, (question, reply)),
        )
        snapshot = _public_state(session)
        self._session = session
        return snapshot, reply

    def prepare_investigation(
        self, session_id: str, expected_state_version: int, question: str, conversation: "TextConversation",
    ) -> PreparedInvestigation:
        """Prepare an internal reply and candidates without changing official state."""
        current = self._require_transition(session_id, expected_state_version, ("INVESTIGATING",))
        reply = conversation.refusal_for(question)
        candidates: tuple[str, ...] = ()
        if reply is None:
            snapshot = _public_state(current)
            result = conversation.analyze_intents(snapshot, question, _intent_vocabulary(current))
            self._require_transition(session_id, expected_state_version, ("INVESTIGATING",))
            candidates = select_disclosure_candidates(current.scenario, current.clue_state, result.intent_ids)
            evidence = project_investigation_evidence(current.scenario, current.clue_state, candidates)
            reply = conversation.reply_with_materials(snapshot, question, evidence)

        self._require_transition(session_id, expected_state_version, ("INVESTIGATING",))
        return PreparedInvestigation(session_id, expected_state_version, question, reply, candidates)

    def close_game(self, session_id: str, expected_state_version: int) -> dict[str, JsonValue]:
        """Return a final confirmation and invalidate the session identifier."""
        current = self._require_transition(session_id, expected_state_version, ("BRIEFING", "INVESTIGATING"))
        session = replace(current, phase="CLOSED", state_version=current.state_version + 1)
        snapshot = _public_state(session)
        self._session = None
        return snapshot

    def _require_session(self, session_id: str) -> _Session:
        session = self._session
        if session is None or not isinstance(session_id, str) or session.session_id != session_id:
            raise GameSessionError("session_mismatch")
        return session

    def _require_transition(
        self, session_id: str, expected_state_version: int, allowed_phases: tuple[_Phase, ...],
    ) -> _Session:
        session = self._require_session(session_id)
        if type(expected_state_version) is not int or expected_state_version != session.state_version:
            raise GameSessionError("state_conflict")
        if session.phase not in allowed_phases:
            raise GameSessionError("invalid_phase")
        return session
