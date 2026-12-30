"""VM-6j integration through the real store and session manager with scripted providers."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

from bridge.provider_contract import LLMRole
from bridge.text_conversation import TextConversation
from game import game_session
from game.game_session import GameSessionError, GameSessionManager
from game.scenario_generation import ScenarioGenerationError
from game.scenario_generation_pipeline import run_scenario_generation
from game.scenario_store import ScenarioStore
from tests.fakes.fake_llm import FakeLLM
from tests.fakes.scripted_response import ResponseGate
from tests.unit.test_generated_scenario_validation import _fixture, _request
from tests.unit.test_scenario_generation_pipeline import _reviews, _success
from tests.unit.test_text_conversation import _analysis, _preparation_provider, _success as _reply

_FIXED = Path(__file__).resolve().parents[2] / "scenarios/fixed/case_001.json"
_NOTICE = ("scenario_generation_fallback", "シナリオの生成に失敗したため、固定事件に切り替えます。")


def _provider(number="002", gate=None):
    return FakeLLM({
        LLMRole.SCENARIO_GENERATOR: [replace(_success(_fixture(number).decode()), gate=gate)],
        LLMRole.SCENARIO_REVIEWER: _reviews(number),
    })


class ScenarioGameStartTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())) / "generated"
        self.store = ScenarioStore(self.root)
        self.manager = GameSessionManager(store=self.store)
        self.notice = Mock(return_value=None)
        self.fake = _provider()

    @contextmanager
    def open_provider(self):
        yield self.fake

    def start(self, request_id="one", **kwargs):
        return self.manager.new_generated_game(request_id, None, self.open_provider, self.notice, **kwargs)

    def turn(self, state, intent):
        sid, version = state["session_id"], state["state_version"]
        conversation = TextConversation(_preparation_provider(_analysis(intent), _reply()))
        proposal = self.manager.propose_turn(sid, version, "記録を教えてください。", conversation)
        return self.manager.commit_turn(sid, version, proposal, f"turn-{version}")["state"]

    def test_generated_briefing_and_public_boundary(self):
        briefing = self.start()
        self.assertEqual((briefing["scenario_id"], briefing["phase"], briefing["state_version"],
                          briefing["turn_count"], briefing["clues"]), ("CASE-002", "BRIEFING", 0, 0, []))
        self.assertEqual(self.fake.call_count, 4)
        self.notice.assert_not_called()
        data = json.loads(_fixture())
        public = json.dumps(briefing, ensure_ascii=False)
        for hidden in ("truth", "facts", "testimonies", "manifest", "sha256", "request_id", "CL-002",
                       data["truth"]["summary"], data["clues"][1]["canonical_evidence"]):
            self.assertNotIn(hidden, public)
        state = self.manager.start_investigation(briefing["session_id"], 0)
        self.assertEqual([clue["id"] for clue in state["clues"]], ["CL-001"])
        self.assertNotIn("FT-001", json.dumps(state))

    def test_play_both_cases_and_non_elena_results(self):
        for number, intents, answers in (
            ("002", ("ask_key_record", "ask_audit_records"), ("owner", "main_key", "conceal_secret", "locked_box")),
            ("003", ("ask_duty_roster", "ask_equipment_video", "ask_service_order"),
             ("butler", "cleaning_entry", "repair", "toolbox")),
        ):
            with self.subTest(number=number):
                self.fake = _provider(number)
                briefing = self.start(number)
                sid = briefing["session_id"]
                state = self.manager.start_investigation(sid, 0)
                for intent in intents:
                    state = self.turn(state, intent)
                self.assertEqual(len(state["clues"]), len(intents) + 1)
                self.assertEqual(state["turn_count"], len(intents))
                state = self.manager.start_deduction(sid, state["state_version"])
                ids = dict(zip(("actor", "method", "motive", "location"), answers))
                provider = FakeLLM({LLMRole.DEDUCTION_ANALYZER: [_success(json.dumps(ids))]})
                proposal = self.manager.evaluate_deduction(sid, state["state_version"], ids, TextConversation(provider))
                result = self.manager.commit_deduction(
                    sid, proposal["state"]["state_version"], proposal["proposal_id"], "deduction",
                )
                self.assertEqual((result["score"], result["ending"]["outcome"]), (100, "complete"))
                self.assertEqual(result["ending"]["truth_summary"], json.loads(_fixture(number))["truth"]["summary"])
                self.assertEqual(result["ending"]["missing_required_clues"], [])
                self.assertEqual(self.manager.close_game(sid, result["state"]["state_version"])["phase"], "CLOSED")

    def test_reload_and_frozen_session_after_file_change(self):
        first = self.start()
        stored = self.store.load_adopted("CASE-002")
        self.assertEqual(stored.raw_json, _fixture())
        second = self.manager.load_generated_game("CASE-002")
        self.assertNotEqual(first["session_id"], second["session_id"])
        self.assertEqual(self.fake.call_count, 4)
        session = self.manager._session
        canonical = json.dumps(json.loads(stored.raw_json), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        self.assertEqual(session.scenario_digest, sha256(canonical.encode()).hexdigest())
        self.assertNotEqual(session.scenario_digest, stored.sha256)
        path = self.root / "CASE-002/scenario.json"
        data = json.loads(stored.raw_json)
        data["truth"]["actor_id"] = "elena"
        data["disclosure_rules"].clear()
        data["clues"][1]["canonical_evidence"] = "changed"
        path.write_text(json.dumps(data), encoding="utf8")
        with self.assertRaisesRegex(ScenarioGenerationError, "^stored_scenario_invalid$"):
            self.manager.load_generated_game("CASE-002")
        self.assertIs(self.manager._session, session)
        state = self.manager.start_investigation(second["session_id"], 0)
        self.assertEqual(self.turn(state, "ask_key_record")["clues"][1]["canonical_evidence"],
                         json.loads(stored.raw_json)["clues"][1]["canonical_evidence"])
        self.assertEqual(session.scenario["truth"]["actor_id"], "owner")

    def test_external_results_and_paths_rejected(self):
        original = self.manager.new_game(_FIXED)
        outcome = run_scenario_generation(_request(), self.open_provider)
        self.fake = _provider()
        adopted = self.store.generate_and_adopt("parent", None, self.open_provider)
        for value in (replace(outcome), replace(adopted), outcome.candidate, adopted.raw_json,
                      self.root / "CASE-002/scenario.json"):
            with self.assertRaises(ScenarioGenerationError):
                self.manager.load_generated_game(value)
            with self.assertRaises(ScenarioGenerationError):
                self.manager.new_generated_game(value, None, self.open_provider, self.notice)
        with self.assertRaisesRegex(GameSessionError, "^The scenario cannot be started"):
            self.manager.new_game(self.root / "CASE-002/scenario.json")
        self.assertEqual(self.manager.get_state(original["session_id"]), original)
        self.assertEqual(self.fake.call_count, 4)

    def test_switches_and_state_isolation(self):
        fixed = self.manager.new_game(_FIXED)
        first = self.start()
        state = self.manager.start_investigation(first["session_id"], 0)
        state = self.turn(state, "ask_key_record")
        self.manager.propose_turn(first["session_id"], state["state_version"], "次の記録は？",
                                  TextConversation(_preparation_provider(_analysis("ask_audit_records"), _reply())))
        previous = self.manager._session
        self.assertTrue(previous.conversation_history)
        self.assertIsNotNone(previous.pending_turn)
        self.fake = _provider("003")
        second = self.start("two")
        for old in (fixed, first):
            with self.assertRaises(GameSessionError) as caught:
                self.manager.get_state(old["session_id"])
            self.assertEqual(caught.exception.code, "session_mismatch")
        session = self.manager._session
        self.assertEqual((second["phase"], second["turn_count"], second["state_version"]), ("BRIEFING", 0, 0))
        self.assertEqual(session.clue_state.discovered_clue_ids, {"CL-001"})
        self.assertEqual(session.conversation_history, ())
        self.assertNotEqual(session.psychology, previous.psychology)
        for field in ("pending_turn", "pending_deduction", "deduction_result", "last_commit", "last_deduction_commit"):
            self.assertIsNone(getattr(session, field))
        self.assertEqual(self.manager.new_game(_FIXED)["scenario_id"], "CASE-001")
        self.assertEqual(self.manager.load_generated_game("CASE-003")["scenario_id"], "CASE-003")

    def test_failures_preserve_active_session(self):
        original = self.manager.new_game(_FIXED)
        state = self.turn(self.manager.start_investigation(original["session_id"], 0), "ask_key")
        session = self.manager._session
        for function, error in (("generate_and_adopt", ScenarioGenerationError("scenario_storage_unavailable")),
                                ("generate_and_adopt", ScenarioGenerationError("generation_unavailable")),
                                ("load_adopted", ScenarioGenerationError("stored_scenario_invalid"))):
            with patch.object(self.store, function, side_effect=error):
                with self.assertRaises(ScenarioGenerationError):
                    if function == "generate_and_adopt":
                        self.start(error.code)
                    else:
                        self.manager.load_generated_game("CASE-002")
            self.assertIs(self.manager._session, session)
        adopted = self.store.generate_and_adopt("parent", None, self.open_provider)
        for value in (replace(adopted, sha256="wrong"), replace(adopted, case_id="CASE-003"), object()):
            with patch.object(self.store, "load_adopted", return_value=value):
                with self.assertRaises(GameSessionError):
                    self.manager.load_generated_game("CASE-002")
        for name in ("_prepare_session", "_public_state"):
            with patch.object(game_session, name, side_effect=RuntimeError("private")):
                with self.assertRaises(GameSessionError) as caught:
                    self.manager.load_generated_game("CASE-002")
                self.assertNotIn("private", str(caught.exception))
        self.assertIs(self.manager._session, session)
        self.assertEqual(self.manager.get_state(original["session_id"]), state)

    def test_fallback_notice_before_commit(self):
        original = self.manager.new_game(_FIXED)
        self.fake = FakeLLM({LLMRole.SCENARIO_GENERATOR: [_success("{")] * 4})
        self.notice.side_effect = lambda *args: self.assertEqual(self.manager.get_state(original["session_id"]), original)
        result = self.start()
        self.notice.assert_called_once_with(*_NOTICE)
        self.assertEqual((result["scenario_id"], result["phase"]), ("CASE-001", "BRIEFING"))
        self.assertNotEqual(result["session_id"], original["session_id"])
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertEqual(self.fake.call_count, 4)

    def test_notification_failure_and_cancellation(self):
        original = self.manager.new_game(_FIXED)
        for name in ("failed", "false", "cancelled"):
            cancel = Event()
            self.fake = FakeLLM({LLMRole.SCENARIO_GENERATOR: [_success("{")] * 4})
            self.notice = Mock(return_value=False)
            if name == "failed":
                self.notice.side_effect = RuntimeError("private")
            elif name == "cancelled":
                self.notice.side_effect = lambda *args: cancel.set()
            error = ScenarioGenerationError if name == "cancelled" else GameSessionError
            with self.assertRaises(error):
                self.start(name, cancelled=cancel)
            self.notice.assert_called_once_with(*_NOTICE)
            self.assertEqual(self.manager.get_state(original["session_id"]), original)

    def test_cancel_after_save_and_after_start(self):
        old = self.manager.new_game(_FIXED)
        cancel = Event()
        original = self.store.generate_and_adopt

        def saved(*args, **kwargs):
            result = original(*args, **kwargs)
            cancel.set()
            return result

        with patch.object(self.store, "generate_and_adopt", side_effect=saved):
            with self.assertRaisesRegex(ScenarioGenerationError, "^cancelled$"):
                self.start(cancelled=cancel)
        self.assertEqual(self.manager.get_state(old["session_id"]), old)
        self.assertEqual(self.store.load_adopted("CASE-002").raw_json, _fixture())
        cancel = Event()
        state = self.manager.load_generated_game("CASE-002", cancelled=cancel)
        cancel.set()
        self.assertEqual(self.manager.get_state(state["session_id"]), state)

    def test_delayed_generation_cancellation_replacement_and_close(self):
        for action in ("cancel", "replace", "close"):
            with self.subTest(action=action):
                previous = self.manager.new_game(_FIXED)
                gate = ResponseGate(deliver_after_cancel=True)
                self.fake = _provider(gate=gate)
                cancel = Event()
                with ThreadPoolExecutor(max_workers=1) as pool:
                    future = pool.submit(self.start, action, cancelled=cancel)
                    try:
                        self.assertTrue(gate.wait_until_started())
                        with self.assertRaises(GameSessionError) as caught:
                            self.start(action)
                        self.assertEqual(caught.exception.code, "request_conflict")
                        if action == "cancel":
                            cancel.set()
                        elif action == "replace":
                            self.fake = _provider("003")
                            previous = self.start("new")
                        else:
                            self.manager.close_game(previous["session_id"], 0)
                    finally:
                        gate.release()
                    with self.assertRaisesRegex(ScenarioGenerationError, "^cancelled$"):
                        future.result(timeout=5)
                if action == "close":
                    self.assertIsNone(self.manager._session)
                else:
                    self.assertEqual(self.manager.get_state(previous["session_id"]), previous)
                self.assertFalse((self.root / "CASE-002").exists())

    def test_superseded_saved_result_cannot_replace_new_session(self):
        previous = self.manager.new_game(_FIXED)
        original = self.store.generate_and_adopt
        ready, release = Event(), Event()

        def delayed(*args, **kwargs):
            result = original(*args, **kwargs)
            ready.set()
            if not release.wait(5):
                raise RuntimeError
            return result

        with patch.object(self.store, "generate_and_adopt", side_effect=delayed):
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(self.start)
                try:
                    self.assertTrue(ready.wait(5))
                    self.assertEqual(self.manager.get_state(previous["session_id"]), previous)
                    current = self.manager.load_generated_game("CASE-002")
                finally:
                    release.set()
                with self.assertRaisesRegex(ScenarioGenerationError, "^cancelled$"):
                    future.result(timeout=5)
        self.assertEqual(self.manager.get_state(current["session_id"]), current)
        self.assertEqual(self.store.load_adopted("CASE-002").raw_json, _fixture())

    def test_duplicate_request_does_not_start_twice(self):
        first = self.start()
        with self.assertRaises(GameSessionError) as caught:
            self.start()
        self.assertEqual(caught.exception.code, "request_conflict")
        self.assertEqual(self.fake.call_count, 4)
        self.assertEqual(self.manager.get_state(first["session_id"]), first)
        self.manager.close_game(first["session_id"], 0)
        with self.assertRaises(GameSessionError):
            self.start()
        self.assertIsNone(self.manager._session)

    def _race_start(self, hook, operation, *, error, code):
        entered, release = Event(), Event()
        original = getattr(game_session, hook)

        def pause(*args, **kwargs):
            if not entered.is_set():
                entered.set()
                if not release.wait(5):
                    raise TimeoutError
            return original(*args, **kwargs)

        with patch.object(game_session, hook, side_effect=pause):
            with ThreadPoolExecutor(max_workers=1) as pool:
                old = pool.submit(operation)
                try:
                    self.assertTrue(entered.wait(5))
                    current = self.start()
                finally:
                    release.set()
                with self.assertRaises(error) as caught:
                    old.result(timeout=5)
                self.assertEqual(caught.exception.code, code)
        self.assertEqual(self.manager.get_state(current["session_id"]), current)
        self.assertEqual(current["scenario_id"], "CASE-002")
        self.assertEqual(self.manager._session.clue_state.discovered_clue_ids, {"CL-001"})
        self.assertIsNone(self.manager._session.pending_turn)
        self.assertIsNone(self.manager._session.deduction_result)

    def test_r1_01_delayed_fixed_start_cannot_replace_generated(self):
        self._race_start("load_validated_scenario", lambda: self.manager.new_game(_FIXED),
                         error=ScenarioGenerationError, code="cancelled")

    def test_r1_02_delayed_generation_cannot_replace_fixed(self):
        gate = ResponseGate(deliver_after_cancel=True)
        self.fake = _provider(gate=gate)
        with ThreadPoolExecutor(max_workers=1) as pool:
            old = pool.submit(self.start)
            try:
                self.assertTrue(gate.wait_until_started())
                fixed = self.manager.new_game(_FIXED)
            finally:
                gate.release()
            with self.assertRaisesRegex(ScenarioGenerationError, "^cancelled$"):
                old.result(timeout=5)
        self.assertEqual(self.manager.get_state(fixed["session_id"]), fixed)
        self.assertFalse((self.root / "CASE-002").exists())

    def test_r1_03_delayed_investigation_cannot_restore_old_session(self):
        sid = self.manager.new_game(_FIXED)["session_id"]
        self._race_start("_public_state", lambda: self.manager.start_investigation(sid, 0),
                         error=GameSessionError, code="session_mismatch")

    def test_r1_04_delayed_turn_commit_cannot_restore_old_evidence(self):
        sid = self.manager.new_game(_FIXED)["session_id"]
        self.manager.start_investigation(sid, 0)
        conversation = TextConversation(_preparation_provider(_analysis("ask_key"), _reply()))
        proposal = self.manager.propose_turn(sid, 1, "鍵について教えてください。", conversation)
        self._race_start("_public_state", lambda: self.manager.commit_turn(sid, 1, proposal, "old-turn"),
                         error=GameSessionError, code="session_mismatch")
        self.assertEqual(self.manager._session.conversation_history, ())
        self.assertIsNone(self.manager._session.last_commit)

    def test_r1_05_delayed_deduction_cannot_restore_old_result(self):
        sid = self.manager.new_game(_FIXED)["session_id"]
        self.manager.start_investigation(sid, 0)
        self.manager.start_deduction(sid, 1)
        proposal = self.manager.accept_deduction(sid, 2, dict.fromkeys(("actor", "method", "motive", "location")))
        self._race_start("_public_state", lambda: self.manager.commit_deduction(
            sid, 3, proposal["proposal_id"], "old-deduction",
        ), error=GameSessionError, code="session_mismatch")
        self.assertIsNone(self.manager._session.last_deduction_commit)

    def test_r1_same_version_pending_proposal_prevents_stale_update(self):
        sid = self.manager.new_game(_FIXED)["session_id"]
        self.manager.start_investigation(sid, 0)
        conversation = TextConversation(_preparation_provider(_analysis("ask_key"), _reply()))
        prepared = self.manager.prepare_investigation(sid, 1, "鍵について教えてください。", conversation)
        original = game_session._public_state
        entered, release = Event(), Event()

        def pause(session):
            if session.phase == "DEDUCTION":
                entered.set()
                if not release.wait(5):
                    raise TimeoutError
            return original(session)

        with patch.object(game_session, "_public_state", side_effect=pause):
            with ThreadPoolExecutor(max_workers=1) as pool:
                old = pool.submit(self.manager.start_deduction, sid, 1)
                try:
                    self.assertTrue(entered.wait(5))
                    proposal = self.manager.accept_turn(prepared)
                finally:
                    release.set()
                with self.assertRaises(GameSessionError) as caught:
                    old.result(timeout=5)
                self.assertEqual(caught.exception.code, "state_conflict")
        self.assertEqual(self.manager.get_state(sid)["state_version"], 1)
        self.manager.cancel_turn(sid, 1, proposal)
