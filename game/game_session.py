"""Own one in-memory game session and project its public state."""

from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field, replace
from hashlib import sha256
import json
from pathlib import Path
from threading import Event, Lock
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal
from unicodedata import normalize
from uuid import uuid4

from bridge.provider_contract import LLMProvider
from game.clue_state import ClueState, register_clues
from game.disclosure_rules import select_disclosure_candidates
from game.investigation_context import PreparedInvestigation, finalize_reply_text, project_investigation_evidence
from game.scenario_generation import ScenarioGenerationError, ScenarioGenerationRequest
from game.scenario_generation_pipeline import FallbackOutcome
from game.scenario_hint import ScenarioHint, build_hint
from game.scenario_store import AdoptedScenario, ScenarioStore
from game.scenario_schema import DEDUCTION_FIELDS, JsonValue
from game.scenario_validation import load_validated_scenario, parse_validated_scenario

if TYPE_CHECKING:
    from bridge.text_conversation import TextConversation

__all__ = ["GameSessionError", "GameSessionManager"]

type _Phase = Literal["BRIEFING", "INVESTIGATING", "DEDUCTION", "EVALUATING", "RESULT", "CLOSED"]
# The scenario schema establishes the shape of these nested mappings.
type _FrozenObject = Mapping[str, Any]
type _FrozenValue = str | int | bool | _FrozenObject | tuple[_FrozenValue, ...]

_MESSAGES = {
    "invalid_scenario_start": "The scenario cannot be started.",
    "fallback_notification_failed": "The fallback notification could not be delivered.",
    "invalid_request": "The history cursor is invalid.",
    "session_mismatch": "The game session is not active.",
    "state_conflict": "The expected game state version does not match.",
    "invalid_phase": "The operation is unavailable in the current game phase.",
    "proposal_pending": "An investigation proposal is already pending.",
    "proposal_mismatch": "The investigation proposal is not pending.",
    "cancelled": "The generation request was cancelled.",
    "request_conflict": "The commit request ID was used with different content.",
}
_HISTORY_PAGE_SIZE = 20
_INTERACTION_DELTAS = {
    "neutral": (0, 0, 0),
    "polite": (2, -1, 0),
    "empathetic": (3, -2, -1),
    "accusatory": (-2, 3, 2),
    "contradiction": (0, 2, 3),
}


class GameSessionError(ValueError):
    """The operation could not be applied to the active session."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(_MESSAGES[code])


@dataclass(frozen=True, slots=True)
class _PendingTurn:
    proposal_id: str
    prepared: PreparedInvestigation


@dataclass(frozen=True, slots=True)
class _CommittedProposal:
    request_id: str
    proposal_id: str
    base_state_version: int
    payload_json: str


@dataclass(frozen=True, slots=True)
class _DeductionResult:
    correct: tuple[bool, ...]
    score: int
    outcome: str


@dataclass(frozen=True, slots=True)
class _Psychology:
    trust: int = 30
    wariness: int = 60
    agitation: int = 10
    confirmed_questions: frozenset[str] = field(default_factory=frozenset, repr=False)

    @property
    def expression_id(self) -> str:
        if self.wariness >= 85 and self.agitation >= 70:
            return "angry"
        if self.agitation >= 55 or self.wariness >= 75:
            return "worried"
        if self.agitation >= 35:
            return "surprised"
        if self.trust >= 55 and self.wariness <= 45 and self.agitation <= 25:
            return "smile"
        return "normal"

    def after_question(self, question: str, interaction_style: str | None) -> "_Psychology":
        key = " ".join(normalize("NFKC", question).split()).casefold()
        if key in self.confirmed_questions:
            return self

        confirmed_questions = self.confirmed_questions | {key}
        if interaction_style is None:
            return replace(self, confirmed_questions=confirmed_questions)

        trust, wariness, agitation = _INTERACTION_DELTAS[interaction_style]
        return _Psychology(
            trust=max(0, min(100, self.trust + trust)),
            wariness=max(0, min(100, self.wariness + wariness)),
            agitation=max(0, min(100, self.agitation + agitation)),
            confirmed_questions=confirmed_questions,
        )


@dataclass(frozen=True, slots=True)
class _Session:
    session_id: str
    scenario: _FrozenObject
    scenario_digest: str
    clue_state: ClueState
    psychology: _Psychology = field(default_factory=_Psychology, repr=False)
    phase: _Phase = "BRIEFING"
    state_version: int = 0
    turn_count: int = 0
    conversation_history: tuple[tuple[str, str], ...] = ()
    deduction_result: _DeductionResult | None = None
    pending_deduction: tuple[str, tuple[str | None, ...]] | None = None
    last_deduction_commit: _CommittedProposal | None = None
    pending_turn: _PendingTurn | None = None
    last_commit: _CommittedProposal | None = None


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
        "expression_id": session.psychology.expression_id,
        "character": {key: character[key] for key in ("id", "name", "role", "portrait_asset_id")},
        "clues": clues,
    }


def _intent_vocabulary(session: _Session) -> tuple[dict[str, str], ...]:
    return tuple(
        {key: intent[key] for key in ("id", "label", "description")}
        for intent in session.scenario["intents"]
    )


def _ending_details(session: _Session, result: _DeductionResult) -> dict[str, JsonValue]:
    scenario = session.scenario
    truth = scenario["truth"]
    acquired = session.clue_state.discovered_clue_ids
    evidence = {
        clue["id"]: {
            "id": clue["id"], "title": clue["title"], "text": clue["canonical_evidence"],
            "acquired": clue["id"] in acquired,
        } for clue in scenario["clues"]
    }
    ending = scenario["endings"][result.outcome]
    return {
        "outcome": result.outcome, "title": ending["title"], "text": ending["text"],
        "items": {
            field: {
                "correct": correct,
                "truth_label": next(item["label"] for item in scenario["deduction_vocabulary"][field]
                                    if item["id"] == truth[f"{field}_id"]),
                "evidence": [evidence[clue_id] for clue_id in scenario["deduction_rules"][field]["evidence_clue_ids"]],
            } for field, correct in zip(DEDUCTION_FIELDS, result.correct)
        },
        "truth_summary": truth["summary"],
        "missing_required_clues": [evidence[clue["id"]] for clue in scenario["clues"]
                                   if clue["required"] and clue["id"] not in acquired],
    }


class GameSessionManager:
    """Manage a single active session for a caller that serializes operations."""

    def __init__(self, *, store: ScenarioStore | None = None) -> None:
        if store is not None and type(store) is not ScenarioStore:
            raise TypeError("Expected a trusted ScenarioStore.")
        self._store = store if store is not None else ScenarioStore()
        self._session: _Session | None = None
        self._start_lock = Lock()
        self._pending_start: Event | None = None
        self._generation_ids: set[str] = set()

    def new_game(self, path: Path) -> dict[str, JsonValue]:
        """Keep the trusted local file entry point limited to fixed scenarios."""
        with self._starting(None) as token:
            data = load_validated_scenario(path)
            if data["metadata"]["source"] != "fixed":
                raise GameSessionError("invalid_scenario_start")
            session = _prepare_session(data)
            snapshot = _public_state(session)
            self._commit_start(token, session)
            return snapshot

    def _supersede_start(self) -> None:
        if self._pending_start is not None:
            self._pending_start.set()
            self._pending_start = None

    @contextmanager
    def _starting(self, cancelled: Event | None, request_id: str | None = None) -> Iterator[Event]:
        token = cancelled if cancelled is not None else Event()
        with self._start_lock:
            if token.is_set():
                raise ScenarioGenerationError("cancelled")
            if request_id is not None:
                if request_id in self._generation_ids:
                    raise GameSessionError("request_conflict")
                self._generation_ids.add(request_id)
            self._supersede_start()
            self._pending_start = token
        try:
            yield token
        finally:
            with self._start_lock:
                if self._pending_start is token:
                    self._pending_start = None

    def _check_start(self, token: Event) -> None:
        if self._pending_start is not token or token.is_set():
            raise ScenarioGenerationError("cancelled")

    def new_generated_game(
        self,
        request_id: str,
        conditions: Mapping[str, str] | None,
        open_provider: Callable[[], AbstractContextManager[LLMProvider]],
        notify_fallback: Callable[[str, str], bool | None],
        *,
        cancelled: Event | None = None,
        observe: Callable | None = None,
        method: str | None = None,
        control=None,
    ) -> dict[str, JsonValue]:
        """Generate and adopt internally. Only the public briefing leaves this method."""
        inputs = ScenarioGenerationRequest(request_id, "CASE-002", conditions)
        with self._starting(cancelled, inputs.request_id) as token:
            outcome = self._store.generate_and_adopt(
                inputs.request_id, inputs.conditions, open_provider, cancelled=token, observe=observe,
                method=method, control=control,
            )
            return self._start_adopted(outcome, token, parent_id=inputs.request_id, notify=notify_fallback)

    def load_generated_game(
        self, case_id: str, *, cancelled: Event | None = None,
    ) -> dict[str, JsonValue]:
        """Start a saved case only after the store has verified the persisted pair."""
        with self._starting(cancelled) as token:
            outcome = self._store.load_adopted(case_id)
            return self._start_adopted(outcome, token, case_id=case_id)

    def _start_adopted(
        self,
        outcome: AdoptedScenario | FallbackOutcome,
        token: Event,
        *,
        parent_id: str | None = None,
        case_id: str | None = None,
        notify: Callable[[str, str], bool | None] | None = None,
    ) -> dict[str, JsonValue]:
        with self._start_lock:
            self._check_start(token)
        try:
            if parent_id is not None and outcome.parent_request_id != parent_id:
                raise ValueError
            if type(outcome) is AdoptedScenario:
                if (case_id is not None and outcome.case_id != case_id
                        or outcome.parent_request_id == outcome.trial_request_id
                        or sha256(outcome.raw_json).hexdigest() != outcome.sha256):
                    raise ValueError
                source = "generated"
            elif type(outcome) is FallbackOutcome and parent_id is not None and outcome.case_id == "CASE-001":
                source = "fixed"
            else:
                raise ValueError
            if type(outcome.raw_json) is not bytes:
                raise ValueError
            data = parse_validated_scenario(outcome.raw_json)
            if data["metadata"]["id"] != outcome.case_id or data["metadata"]["source"] != source:
                raise ValueError
            session = _prepare_session(data)
            snapshot = _public_state(session)
        except Exception:
            raise GameSessionError("invalid_scenario_start") from None

        if isinstance(outcome, FallbackOutcome):
            with self._start_lock:
                self._check_start(token)
            try:
                if notify is None or notify(outcome.notification_code, outcome.notification_text) is False:
                    raise ValueError
            except Exception:
                raise GameSessionError("fallback_notification_failed") from None

        self._commit_start(token, session)
        return snapshot

    def _commit_start(self, token: Event, session: _Session) -> None:
        with self._start_lock:
            self._check_start(token)
            self._session = session
            self._pending_start = None

    def _require_current(self, current: _Session) -> None:
        """Check the exact snapshot under the session lock, including pending proposals."""
        if self._require_session(current.session_id) is not current:
            raise GameSessionError("state_conflict")

    def _commit_update(self, current: _Session, updated: _Session | None) -> None:
        """Publish only from the exact snapshot used to prepare the change.

        Pending proposals can change without a version increment. Keep the
        identity check and assignment together, outside projection and I/O.
        """
        with self._start_lock:
            self._require_current(current)
            if updated is None:
                self._supersede_start()
            self._session = updated

    def start_investigation(self, session_id: str, expected_state_version: int) -> dict[str, JsonValue]:
        """Advance a briefing once and make the initial clues public."""
        current = self._require_transition(session_id, expected_state_version, ("BRIEFING",))
        return self._change_phase(current, "INVESTIGATING")

    def start_deduction(self, session_id: str, expected_state_version: int) -> dict[str, JsonValue]:
        """Enter deduction once all investigation proposals have been resolved."""
        current = self._require_transition(session_id, expected_state_version, ("INVESTIGATING",))
        self._require_no_pending(current)
        return self._change_phase(current, "DEDUCTION")

    def return_to_investigation(self, session_id: str, expected_state_version: int) -> dict[str, JsonValue]:
        """Resume the same investigation without applying any answers."""
        current = self._require_transition(session_id, expected_state_version, ("DEDUCTION",))
        return self._change_phase(current, "INVESTIGATING")

    def evaluate_deduction(
        self, session_id: str, expected_state_version: int, answers: dict[str, str], conversation: "TextConversation",
    ) -> dict:
        work = self.deduction_work(session_id, expected_state_version, answers, conversation)
        return self.accept_deduction(session_id, expected_state_version, work())

    def deduction_work(
        self, session_id: str, expected_state_version: int, answers: dict[str, str], conversation: "TextConversation",
    ) -> Callable[[], dict]:
        current = self._require_transition(session_id, expected_state_version, ("DEDUCTION",))
        vocabulary = current.scenario["deduction_vocabulary"]
        submitted = dict(answers)
        return lambda: conversation.analyze_deduction(submitted, vocabulary)

    def accept_deduction(self, session_id: str, expected_state_version: int, interpreted: dict) -> dict:
        current = self._require_transition(session_id, expected_state_version, ("DEDUCTION",))
        vocabulary = current.scenario["deduction_vocabulary"]
        proposal_id = str(uuid4())
        labels = {
            field: next((item["label"] for item in vocabulary[field] if item["id"] == interpreted[field]), None)
            for field in DEDUCTION_FIELDS
        }
        session = replace(current, phase="EVALUATING", state_version=current.state_version + 1,
                          pending_deduction=(proposal_id, tuple(interpreted[field] for field in DEDUCTION_FIELDS)))
        snapshot = _public_state(session)
        self._commit_update(current, session)
        return {"state": snapshot, "proposal_id": proposal_id, "interpretation": labels}

    def cancel_deduction(self, session_id: str, expected_state_version: int, proposal_id: str) -> dict:
        current = self._require_transition(session_id, expected_state_version, ("EVALUATING",))
        self._require_deduction(current, proposal_id)
        return self._change_phase(current, "DEDUCTION", clear_deduction=True)

    def commit_deduction(
        self, session_id: str, expected_state_version: int, proposal_id: str, request_id: str,
    ) -> dict:
        current = self._require_session(session_id)
        prior = current.last_deduction_commit
        if prior is not None and prior.request_id == request_id:
            if (type(expected_state_version) is not int or expected_state_version != prior.base_state_version
                    or proposal_id != prior.proposal_id):
                raise GameSessionError("request_conflict")
            return json.loads(prior.payload_json)
        self.reject_committed_request_reuse(request_id)
        current = self._require_transition(session_id, expected_state_version, ("EVALUATING",))
        answers = self._require_deduction(current, proposal_id)
        truth = current.scenario["truth"]
        correct = tuple(answer == truth[f"{field}_id"] for field, answer in zip(DEDUCTION_FIELDS, answers))
        score = 25 * sum(correct)
        outcome = "complete" if score == 100 else "partial" if score >= 50 else "unresolved"
        result = _DeductionResult(correct, score, outcome)
        session = replace(current, phase="RESULT", state_version=current.state_version + 1,
                          pending_deduction=None, deduction_result=result)
        payload = {"state": _public_state(session), "score": result.score, "ending": _ending_details(session, result)}
        commit = _CommittedProposal(request_id, proposal_id, expected_state_version, json.dumps(payload))
        self._commit_update(current, replace(session, last_deduction_commit=commit))
        return payload

    @staticmethod
    def _require_deduction(session: _Session, proposal_id: str) -> tuple[str | None, ...]:
        pending = session.pending_deduction
        if pending is None or pending[0] != proposal_id:
            raise GameSessionError("proposal_mismatch")
        return pending[1]

    def _change_phase(
        self, current: _Session, phase: _Phase, *, clear_deduction: bool = False,
    ) -> dict[str, JsonValue]:
        session = replace(current, phase=phase, state_version=current.state_version + 1,
                          pending_deduction=None if clear_deduction else current.pending_deduction)
        snapshot = _public_state(session)
        self._commit_update(current, session)
        return snapshot

    def get_state(self, session_id: str) -> dict[str, JsonValue]:
        """Return a fresh public snapshot of the active session."""
        return _public_state(self._require_session(session_id))

    def recovery_state(self, session_id: str) -> dict[str, JsonValue]:
        """Project only confirmed state and the latest display data for its phase."""
        session = self._require_session(session_id)
        state = _public_state(session)
        if session.phase == "RESULT":
            return json.loads(session.last_deduction_commit.payload_json)
        recovery = {"state": state}
        if session.phase == "INVESTIGATING":
            recovery["reply_text"] = session.conversation_history[-1][1] if session.turn_count else None
        return recovery

    def get_intent_vocabulary(self, session_id: str) -> tuple[dict[str, str], ...]:
        """Project the neutral intent vocabulary for this session's analyzer."""
        return _intent_vocabulary(self._require_session(session_id))

    def confirmed_reply(self, session_id: str, expected_state_version: int, turn: int) -> str:
        """Return the exact reply from a committed investigation turn."""
        session = self._require_transition(session_id, expected_state_version, ("INVESTIGATING",))
        if not 1 <= turn <= len(session.conversation_history):
            raise GameSessionError("state_conflict")
        return session.conversation_history[turn - 1][1]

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
        self._require_no_pending(current)
        reply = respond(_public_state(current), question)
        current = self._require_transition(session_id, expected_state_version, ("INVESTIGATING",))
        self._require_no_pending(current)
        session = replace(
            current,
            state_version=current.state_version + 1,
            turn_count=current.turn_count + 1,
            conversation_history=(*current.conversation_history, (question, reply)),
            psychology=current.psychology.after_question(question, None),
        )
        snapshot = _public_state(session)
        self._commit_update(current, session)
        return snapshot, reply

    def prepare_investigation(
        self, session_id: str, expected_state_version: int, question: str, conversation: "TextConversation",
    ) -> PreparedInvestigation:
        """Prepare an internal reply and candidates without changing official state."""
        current = self._require_transition(session_id, expected_state_version, ("INVESTIGATING",))
        def check_current():
            self._require_transition(session_id, expected_state_version, ("INVESTIGATING",))

        prepared = self._build_investigation(current, question, conversation, check_current)
        check_current()
        return prepared

    @staticmethod
    def _build_investigation(
        current: _Session, question: str, conversation: "TextConversation", check_current: Callable[[], None],
    ) -> PreparedInvestigation:
        reply = conversation.refusal_for(question)
        candidates: tuple[str, ...] = ()
        interaction_style = None
        if reply is None:
            snapshot = _public_state(current)
            result = conversation.analyze_intents(snapshot, question, _intent_vocabulary(current))
            check_current()
            interaction_style = result.interaction_style
            candidates, evidence = GameSessionManager._investigation_materials(current, result.intent_ids)
            selection = conversation.reply_with_materials(snapshot, question, evidence)
            reply = finalize_reply_text(evidence, selection)
        return PreparedInvestigation(
            current.session_id, current.state_version, question, reply, candidates, interaction_style,
        )

    def get_hint(self, session_id: str, expected_state_version: int) -> ScenarioHint:
        """Return a read-only hint only while the original investigation is current."""
        with self._start_lock:
            current = self._require_transition(session_id, expected_state_version, ("INVESTIGATING",))
            self._require_no_pending(current)
        hint = build_hint(current.scenario, current.clue_state)
        with self._start_lock:
            self._require_current(current)
            return hint

    def investigation_input(
        self, session_id: str, expected_state_version: int,
    ) -> tuple[dict[str, JsonValue], tuple[dict[str, str], ...]]:
        current = self._require_transition(session_id, expected_state_version, ("INVESTIGATING",))
        self._require_no_pending(current)
        return _public_state(current), _intent_vocabulary(current)

    def investigation_materials(
        self, session_id: str, expected_state_version: int, intent_ids: tuple[str, ...],
    ) -> tuple[tuple[str, ...], dict]:
        current = self._require_transition(session_id, expected_state_version, ("INVESTIGATING",))
        self._require_no_pending(current)
        return self._investigation_materials(current, intent_ids)

    @staticmethod
    def _investigation_materials(current: _Session, intent_ids: tuple[str, ...]) -> tuple[tuple[str, ...], dict]:
        candidates = select_disclosure_candidates(current.scenario, current.clue_state, intent_ids)
        return candidates, project_investigation_evidence(current.scenario, current.clue_state, candidates)

    def propose_turn(
        self, session_id: str, expected_state_version: int, question: str, conversation: "TextConversation",
    ) -> str:
        current = self._require_transition(session_id, expected_state_version, ("INVESTIGATING",))
        self._require_no_pending(current)
        return self.accept_turn(self.prepare_investigation(session_id, expected_state_version, question, conversation))

    def accept_turn(self, prepared: PreparedInvestigation) -> str:
        current = self._require_transition(prepared.session_id, prepared.base_state_version, ("INVESTIGATING",))
        self._require_no_pending(current)
        pending = _PendingTurn(str(uuid4()), prepared)
        self._commit_update(current, replace(current, pending_turn=pending))
        return pending.proposal_id

    def commit_turn(
        self, session_id: str, expected_state_version: int, proposal_id: str, request_id: str,
    ) -> dict[str, JsonValue]:
        current = self._require_session(session_id)
        prior = current.last_commit
        if prior is not None and prior.request_id == request_id:
            if (type(expected_state_version) is not int or expected_state_version != prior.base_state_version
                    or proposal_id != prior.proposal_id):
                raise GameSessionError("request_conflict")
            return json.loads(prior.payload_json)

        self.reject_committed_request_reuse(request_id)
        current = self._require_transition(session_id, expected_state_version, ("INVESTIGATING",))
        prepared = self._require_proposal(current, proposal_id).prepared
        session = replace(
            current,
            clue_state=register_clues(current.scenario, current.clue_state, prepared.candidate_clue_ids),
            psychology=current.psychology.after_question(prepared.question, prepared.interaction_style),
            state_version=current.state_version + 1,
            turn_count=current.turn_count + 1,
            conversation_history=(*current.conversation_history, (prepared.question, prepared.reply_text)),
            pending_turn=None,
        )
        payload = {"state": _public_state(session), "reply_text": prepared.reply_text}
        committed = _CommittedProposal(request_id, proposal_id, expected_state_version, json.dumps(payload))
        self._commit_update(current, replace(session, last_commit=committed))
        return payload

    def cancel_turn(self, session_id: str, expected_state_version: int, proposal_id: str) -> None:
        current = self._require_transition(session_id, expected_state_version, ("INVESTIGATING",))
        self._require_proposal(current, proposal_id)
        self._commit_update(current, replace(current, pending_turn=None))

    def reject_committed_request_reuse(self, request_id: str) -> None:
        """Reserve the active session's commit request IDs for their original operations."""
        session = self._session
        if session is not None and any(
            commit is not None and request_id == commit.request_id
            for commit in (session.last_commit, session.last_deduction_commit)
        ):
            raise GameSessionError("request_conflict")

    @staticmethod
    def _require_no_pending(session: _Session) -> None:
        if session.pending_turn is not None:
            raise GameSessionError("proposal_pending")

    @staticmethod
    def _require_proposal(session: _Session, proposal_id: str) -> _PendingTurn:
        pending = session.pending_turn
        if pending is None or pending.proposal_id != proposal_id:
            raise GameSessionError("proposal_mismatch")
        return pending

    def close_game(self, session_id: str, expected_state_version: int) -> dict[str, JsonValue]:
        """Return a final confirmation and invalidate the session identifier."""
        current = self._require_transition(
            session_id, expected_state_version, ("BRIEFING", "INVESTIGATING", "DEDUCTION", "EVALUATING", "RESULT"),
        )
        session = replace(current, phase="CLOSED", state_version=current.state_version + 1)
        snapshot = _public_state(session)
        self._commit_update(current, None)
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
