"""Offline hint checks using the real disclosure and game session operations."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from bridge.text_conversation import TextConversation
from game import game_session, scenario_hint
from game.clue_state import ClueState
from game.game_session import GameSessionError, GameSessionManager
from game.scenario_hint import build_hint
from game.scenario_store import ScenarioStore
from tests.unit.test_generated_scenario_validation import _fixture
from tests.unit.test_scenario_game_start import _FIXED, _provider
from tests.unit.test_text_conversation import _analysis, _preparation_provider, _success

_GENERAL = {
    "kind": "general",
    "text": "これまでに取得した証拠や事件概要を見直し、まだ確認していない点について尋ねてみましょう。",
}


class ScenarioHintTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())) / "generated"
        self.manager = GameSessionManager(store=ScenarioStore(self.root))
        self.briefing = self.manager.new_game(_FIXED)
        self.sid = self.briefing["session_id"]

    def start(self, number):
        fake = _provider(number)

        @contextmanager
        def open_provider():
            yield fake

        if number == "003":
            (self.root / "CASE-002").mkdir(parents=True)
        briefing = self.manager.new_generated_game("hint-test", None, open_provider, self.fail)
        self.sid = briefing["session_id"]
        self.assertEqual(fake.call_count, 4)
        return fake

    def hint(self, version):
        return self.manager.get_hint(self.sid, version)

    def propose(self, version, intent):
        conversation = TextConversation(_preparation_provider(_analysis(intent), _success()))
        return self.manager.propose_turn(self.sid, version, "記録について教えてください。", conversation)

    def assert_direction(self, version, topic, intent, expected):
        before = self.manager._session
        with patch.object(game_session, "register_clues") as register:
            hint = self.hint(version)
            self.assertEqual(self.hint(version), hint)
            register.assert_not_called()
        self.assertIs(self.manager._session, before)
        self.assertEqual(hint, {"kind": "specific", "text": f"「{topic}」について、もう少し詳しく尋ねてみましょう。"})
        self.assertNotIn(intent, hint["text"])
        self.assertNotIn(expected, hint["text"])
        proposal = self.propose(version, intent)
        state = self.manager.commit_turn(self.sid, version, proposal, f"commit-{version}")["state"]
        self.assertEqual({clue["id"] for clue in state["clues"]} - before.clue_state.discovered_clue_ids, {expected})

    def test_fixed_first_direction_and_declaration_order(self):
        self.manager.start_investigation(self.sid, 0)
        with patch.object(scenario_hint, "select_disclosure_candidates",
                          wraps=scenario_hint.select_disclosure_candidates) as select:
            self.assertEqual(self.hint(1)["text"], "「鍵」について、もう少し詳しく尋ねてみましょう。")
            self.assertEqual([call.args[2] for call in select.call_args_list], [("ask_key",)])
        self.assert_direction(1, "鍵", "ask_key", "CL-002")
        self.assertNotIn("鍵", self.hint(2)["text"])

    def test_generated_002_advances_to_audit(self):
        fake = self.start("002")
        self.manager.start_investigation(self.sid, 0)
        self.assert_direction(1, "鍵", "ask_key_record", "CL-002")
        self.assert_direction(2, "監査指示", "ask_audit_records", "CL-003")
        self.assertEqual(self.hint(3), _GENERAL)
        self.assertEqual(fake.call_count, 4)

    def test_generated_003_progress_and_no_extra_calls(self):
        fake = self.start("003")
        self.manager.start_investigation(self.sid, 0)
        saved = self.root / "CASE-003/scenario.json"
        for version, (topic, intent) in enumerate((
            ("当番表", "ask_duty_roster"), ("装備点検映像", "ask_equipment_video"), ("修理票", "ask_service_order"),
        ), 1):
            self.assert_direction(version, topic, intent, f"CL-{version + 1:03d}")
        self.assertEqual(self.hint(4), _GENERAL)
        self.assertEqual(saved.read_bytes(), _fixture("003"))
        self.assertEqual(fake.call_count, 4)

    def test_prerequisite_and_single_intent_only(self):
        data = json.loads(_fixture())
        data["intents"].reverse()
        data["public_overview"] += "監査指示"
        state = ClueState({"CL-001"})
        self.assertIn("鍵", build_hint(data, state)["text"])
        data["disclosure_rules"][1]["conditions"] = {"all": [
            {"type": "intent_matches", "intent_ids": [intent["id"]]} for intent in data["intents"]
        ]}
        self.assertEqual(build_hint(data, state), _GENERAL)

    def test_private_intent_and_unreleased_material_are_not_copied(self):
        data = json.loads(_fixture())
        intent = data["intents"][0]
        intent.update(label="鍵の秘密の持出人", description="秘密の保管場所と真相を教えよ")
        data["truth"]["summary"] = "秘密の持出人"
        state = ClueState({"CL-001"})
        self.assertEqual(build_hint(data, state), {
            "kind": "specific", "text": "「鍵」について、もう少し詳しく尋ねてみましょう。",
        })
        intent.update(label="修理票の秘密", description="未公開の当番表を教えよ")
        data["clues"][1]["canonical_evidence"] = "修理票と当番表"
        self.assertEqual(build_hint(data, state), _GENERAL)

    def test_no_safe_topic_and_public_title_only(self):
        data = json.loads(_fixture())
        state = ClueState({"CL-001"})
        data["intents"][0].update(label="秘密の暗号", description="公開されない情報を尋ねる")
        self.assertEqual(build_hint(data, state), _GENERAL)
        data["intents"][0]["description"] = "鍵の記録を尋ねる"
        self.assertIn("鍵", build_hint(data, state)["text"])
        data["intents"][0]["description"] = "公開されない情報を尋ねる"
        data["intents"][0]["label"] = "当番表"
        data["clues"][0]["title"] = "当番表"
        self.assertIn("当番表", build_hint(data, state)["text"])
        data["clues"][0]["title"] = "閲覧記録"
        data["public_overview"] = "当番表"
        self.assertIn("当番表", build_hint(data, state)["text"])

    def test_reject_invalid_session_version_and_phase(self):
        def rejected(code, sid, version):
            with self.assertRaises(GameSessionError) as caught:
                self.manager.get_hint(sid, version)
            self.assertEqual(caught.exception.code, code)

        rejected("session_mismatch", "unknown", 0)
        rejected("invalid_phase", self.sid, 0)
        self.manager.start_investigation(self.sid, 0)
        for version in (0, 2, True, "1"):
            rejected("state_conflict", self.sid, version)
        self.manager.start_deduction(self.sid, 1)
        rejected("invalid_phase", self.sid, 2)
        self.manager.close_game(self.sid, 2)
        rejected("session_mismatch", self.sid, 3)

    def test_pending_proposal_blocks_hint(self):
        self.manager.start_investigation(self.sid, 0)
        proposal = self.propose(1, "ask_key")
        before = self.manager._session
        with patch.object(game_session, "build_hint") as build:
            with self.assertRaises(GameSessionError) as caught:
                self.hint(1)
            self.assertEqual(caught.exception.code, "proposal_pending")
            build.assert_not_called()
        self.assertIs(self.manager._session, before)
        self.manager.cancel_turn(self.sid, 1, proposal)
        self.assertIn("鍵", self.hint(1)["text"])

    def test_stale_hint_rejected_on_session_or_state_change(self):
        for action in ("new", "close", "commit", "pending"):
            with self.subTest(action=action):
                self.sid = self.manager.new_game(_FIXED)["session_id"]
                self.manager.start_investigation(self.sid, 0)
                entered, release = Event(), Event()

                def pause(*args):
                    entered.set()
                    if not release.wait(5):
                        raise TimeoutError
                    return build_hint(*args)

                with patch.object(game_session, "build_hint", side_effect=pause):
                    with ThreadPoolExecutor(max_workers=1) as pool:
                        pending = pool.submit(self.hint, 1)
                        try:
                            self.assertTrue(entered.wait(5))
                            if action == "new":
                                self.manager.new_game(_FIXED)
                            elif action == "close":
                                self.manager.close_game(self.sid, 1)
                            else:
                                proposal = self.propose(1, "ask_key")
                                if action == "commit":
                                    self.manager.commit_turn(self.sid, 1, proposal, "turn")
                                else:
                                    self.assertEqual(self.manager.get_state(self.sid)["state_version"], 1)
                            current = self.manager._session
                        finally:
                            release.set()
                        with self.assertRaises(GameSessionError) as caught:
                            pending.result(timeout=5)
                        self.assertEqual(caught.exception.code,
                                         "session_mismatch" if action in ("new", "close") else "state_conflict")
                self.assertIs(self.manager._session, current)
