"""VM-3d session lifecycle, scenario ownership, and public projection tests."""

from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import UUID

from game.clue_state import ClueState
from game.game_session import GameSessionError, GameSessionManager, _Psychology
from game.scenario_schema import ScenarioSchemaError
from game.scenario_validation import ScenarioValidationError, load_validated_scenario
from tests.unit.test_scenario_validation import _valid_scenario

_CASE_001 = Path(__file__).resolve().parents[2] / "scenarios" / "fixed" / "case_001.json"


class ExpressionTests(unittest.TestCase):
    def test_initial_expression_is_normal(self):
        self.assertEqual(_Psychology().expression_id, "normal")

    def test_expression_thresholds_and_priority(self):
        cases = (
            ((55, 45, 25), "smile"),
            ((54, 45, 25), "normal"),
            ((55, 46, 25), "normal"),
            ((55, 45, 26), "normal"),
            ((55, 45, 34), "normal"),
            ((55, 45, 35), "surprised"),
            ((55, 45, 54), "surprised"),
            ((55, 45, 55), "worried"),
            ((55, 74, 25), "normal"),
            ((55, 75, 25), "worried"),
            ((55, 75, 35), "worried"),
            ((55, 84, 70), "worried"),
            ((55, 85, 69), "worried"),
            ((55, 85, 70), "angry"),
        )
        for values, expression in cases:
            with self.subTest(values=values):
                self.assertEqual(_Psychology(*values).expression_id, expression)


class GameSessionTests(unittest.TestCase):
    def setUp(self):
        self.manager = GameSessionManager()

    def assert_session_error(self, code, operation, *arguments):
        with self.assertRaises(GameSessionError) as raised:
            operation(*arguments)
        self.assertEqual(raised.exception.code, code)
        return str(raised.exception)

    def assert_inactive(self, session_id):
        self.assert_session_error("session_mismatch", self.manager.get_state, session_id)
        self.assert_session_error("session_mismatch", self.manager.start_investigation, session_id, 0)
        self.assert_session_error("session_mismatch", self.manager.close_game, session_id, 0)

    def test_case_001_new_game_returns_briefing(self):
        state = self.manager.new_game(_CASE_001)
        self.assertEqual(state["scenario_id"], "CASE-001")
        self.assertEqual(state["title"], "消えた青い宝石")
        self.assertEqual(state["phase"], "BRIEFING")
        self.assertEqual(state["state_version"], 0)
        self.assertEqual(state["turn_count"], 0)
        self.assertEqual(state["clues"], [])
        original = load_validated_scenario(_CASE_001)
        self.assertEqual(state["public_overview"], original["public_overview"])
        self.assertEqual(state["location"], original["world"]["location"])
        self.assertEqual(state["background_asset_id"], "bg_manor_study")
        self.assertEqual(UUID(state["session_id"]).version, 4)
        self.assertEqual(self.manager.get_state(state["session_id"]), state)

    def test_case_001_investigation_publishes_only_cl_001(self):
        briefing = self.manager.new_game(_CASE_001)
        state = self.manager.start_investigation(briefing["session_id"], 0)
        self.assertEqual(state["phase"], "INVESTIGATING")
        self.assertEqual(state["state_version"], 1)
        self.assertEqual(state["turn_count"], 0)
        self.assertEqual([clue["id"] for clue in state["clues"]], ["CL-001"])
        self.assertEqual(self.manager.get_state(state["session_id"]), state)

    def test_start_twice_with_current_version_is_rejected(self):
        session_id = self.manager.new_game(_CASE_001)["session_id"]
        state = self.manager.start_investigation(session_id, 0)
        self.assert_session_error("invalid_phase", self.manager.start_investigation, session_id, 1)
        self.assertEqual(self.manager.get_state(session_id), state)

    def test_guards_check_id_then_version_then_phase(self):
        self.assert_inactive("before-new-game")
        session_id = self.manager.new_game(_CASE_001)["session_id"]
        state = self.manager.start_investigation(session_id, 0)
        wrong_id_message = self.assert_session_error(
            "session_mismatch", self.manager.start_investigation, "first-old-id", True,
        )
        self.assertEqual(wrong_id_message, self.assert_session_error(
            "session_mismatch", self.manager.start_investigation, "second-old-id", -1,
        ))
        self.assertNotIn("first-old-id", wrong_id_message)
        self.assert_session_error("state_conflict", self.manager.start_investigation, session_id, 0)
        self.assert_session_error("invalid_phase", self.manager.start_investigation, session_id, 1)
        self.assertEqual(self.manager.get_state(session_id), state)

    def test_version_conflicts_for_start_and_close_leave_state_unchanged(self):
        briefing = self.manager.new_game(_CASE_001)
        session_id = briefing["session_id"]
        for version in (1, False, 0.0, "0", None):
            with self.subTest(start_version=version):
                self.assert_session_error("state_conflict", self.manager.start_investigation, session_id, version)
                self.assertEqual(self.manager.get_state(session_id), briefing)
        investigation = self.manager.start_investigation(session_id, 0)
        for version in (0, True, 1.0, "1", None):
            with self.subTest(close_version=version):
                self.assert_session_error("state_conflict", self.manager.close_game, session_id, version)
                self.assertEqual(self.manager.get_state(session_id), investigation)
        self.assertEqual(self.manager.close_game(session_id, 1)["state_version"], 2)

    def test_close_from_briefing_returns_confirmation_and_invalidates_id(self):
        state = self.manager.new_game(_CASE_001)
        session_id = state["session_id"]
        closed = self.manager.close_game(session_id, 0)
        self.assertEqual(closed, dict(state, phase="CLOSED", state_version=1))
        self.assert_inactive(session_id)

    def test_close_from_investigation_hides_evidence_and_invalidates_id(self):
        session_id = self.manager.new_game(_CASE_001)["session_id"]
        state = self.manager.start_investigation(session_id, 0)
        closed = self.manager.close_game(session_id, 1)
        self.assertEqual(closed, dict(state, phase="CLOSED", state_version=2, clues=[]))
        self.assert_inactive(session_id)

    def test_restart_after_close_allocates_fresh_id_and_initial_state(self):
        first = self.manager.new_game(_CASE_001)
        self.manager.start_investigation(first["session_id"], 0)
        self.manager.close_game(first["session_id"], 1)
        second = self.manager.new_game(_CASE_001)
        self.assertNotEqual(first["session_id"], second["session_id"])
        self.assertEqual(UUID(second["session_id"]).version, 4)
        self.assertEqual(second, dict(first, session_id=second["session_id"]))
        self.assertEqual(self.manager._session.conversation_history, ())
        self.assertIsNone(self.manager._session.deduction_result)
        self.assert_inactive(first["session_id"])

    def test_successful_adoption_replaces_a_live_session(self):
        first_id = self.manager.new_game(_CASE_001)["session_id"]
        self.manager.start_investigation(first_id, 0)
        second = self.manager.new_game(_CASE_001)
        self.assertNotEqual(second["session_id"], first_id)
        self.assertEqual((second["phase"], second["state_version"], second["turn_count"]), ("BRIEFING", 0, 0))
        self.assertEqual(second["clues"], [])
        self.assertEqual(self.manager._session.clue_state.discovered_clue_ids, {"CL-001"})
        self.assertFalse(self.manager._session.clue_state.revealed_testimony_ids)
        self.assert_inactive(first_id)

    def test_invalid_scenario_and_read_failure_leave_active_session_unchanged(self):
        session_id = self.manager.new_game(_CASE_001)["session_id"]
        state = self.manager.start_investigation(session_id, 0)
        original = self.manager._session
        with TemporaryDirectory() as directory:
            path = Path(directory) / "scenario.json"
            invalid_reference = _valid_scenario()
            invalid_reference["truth"]["actor_id"] = "unknown_person"
            for content, error, code in (
                (None, ScenarioSchemaError, "read_error"),
                ("{}", ScenarioSchemaError, "invalid_structure"),
                (json.dumps(invalid_reference), ScenarioValidationError, "invalid_reference"),
            ):
                with self.subTest(code=code):
                    if content is not None:
                        path.write_text(content, encoding="utf-8")
                    with self.assertRaises(error) as raised:
                        self.manager.new_game(path)
                    self.assertEqual(raised.exception.code, code)
                    self.assertIs(self.manager._session, original)
                    self.assertEqual(self.manager.get_state(session_id), state)

    def test_adoption_waits_for_public_snapshot_preparation(self):
        original = self.manager.new_game(_CASE_001)
        with patch("game.game_session._public_state", side_effect=RuntimeError("test projection failure")):
            with self.assertRaises(RuntimeError):
                self.manager.new_game(_CASE_001)
        self.assertEqual(self.manager.get_state(original["session_id"]), original)

    def test_scenario_is_deeply_frozen_and_independent_of_loader_dictionary(self):
        source = load_validated_scenario(_CASE_001)
        with patch("game.game_session.load_validated_scenario", return_value=source) as load:
            self.manager.new_game(_CASE_001)
        load.assert_called_once_with(_CASE_001)
        adopted = self.manager._session.scenario
        rule = adopted["disclosure_rules"][1]
        original_condition = rule["conditions"]["intent_ids"]
        source["truth"]["actor_id"] = "butler"
        source["disclosure_rules"][1]["conditions"]["intent_ids"].append("ask_changed")
        source["deduction_rules"]["actor"]["points"] = 0
        self.assertEqual(adopted["truth"]["actor_id"], "elena")
        self.assertEqual(rule["conditions"]["intent_ids"], original_condition)
        self.assertEqual(adopted["deduction_rules"]["actor"]["points"], 25)
        with self.assertRaises(TypeError):
            adopted["truth"] = {}
        with self.assertRaises(TypeError):
            adopted["truth"]["actor_id"] = "butler"
        with self.assertRaises(TypeError):
            rule["conditions"]["intent_ids"][0] = "ask_changed"

    def test_editing_source_file_after_start_does_not_change_adopted_data(self):
        scenario = _valid_scenario()
        with TemporaryDirectory() as directory:
            path = Path(directory) / "scenario.json"
            path.write_text(json.dumps(scenario), encoding="utf-8")
            briefing = self.manager.new_game(path)
            original = self.manager._session
            scenario["metadata"]["title"] = "別の事件"
            scenario["truth"]["method_id"] = "second"
            scenario["clues"][0]["canonical_evidence"] = "変更後の資料。"
            path.write_text(json.dumps(scenario), encoding="utf-8")
            state = self.manager.start_investigation(briefing["session_id"], 0)
            self.assertEqual(state["title"], briefing["title"])
            self.assertNotEqual(state["clues"][0]["canonical_evidence"], scenario["clues"][0]["canonical_evidence"])
            self.assertEqual(self.manager._session.scenario["truth"]["method_id"], "first")
            self.assertEqual(self.manager._session.scenario_digest, original.scenario_digest)

    def test_digest_normalizes_keys_and_spacing_but_preserves_content_and_array_order(self):
        scenario = _valid_scenario()
        compact = json.dumps(scenario, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        expected = sha256(compact.encode("utf-8")).hexdigest()
        with TemporaryDirectory() as directory:
            path = Path(directory) / "scenario.json"
            for text in (compact, json.dumps(scenario, indent=2)):
                with self.subTest(serialization=text[:40]):
                    path.write_text(text, encoding="utf-8")
                    self.manager.new_game(path)
                    self.assertEqual(self.manager._session.scenario_digest, expected)
            scenario["clues"].reverse()
            path.write_text(json.dumps(scenario), encoding="utf-8")
            self.manager.new_game(path)
            self.assertNotEqual(self.manager._session.scenario_digest, expected)
            scenario["clues"].reverse()
            scenario["truth"]["summary"] = "内容の変更。"
            path.write_text(json.dumps(scenario), encoding="utf-8")
            self.manager.new_game(path)
            self.assertNotEqual(self.manager._session.scenario_digest, expected)

    def test_initial_clues_and_testimonies_are_deduplicated_in_scenario_order(self):
        scenario = _valid_scenario()
        scenario["testimonies"][0].update(truthfulness="false", contradicts_fact_ids=["FT-001"])
        scenario["clues"][1]["testimony_ids"] = ["TS-001"]
        scenario["disclosure_rules"][1]["conditions"] = {"type": "initial"}
        scenario["disclosure_rules"].reverse()
        scenario["disclosure_rules"].append(dict(scenario["disclosure_rules"][1], id="rule_extra"))
        with TemporaryDirectory() as directory:
            path = Path(directory) / "scenario.json"
            path.write_text(json.dumps(scenario), encoding="utf-8")
            briefing = self.manager.new_game(path)
        self.assertEqual(briefing["clues"], [])
        self.assertEqual(self.manager._session.clue_state.discovered_clue_ids, {"CL-001", "CL-002"})
        self.assertEqual(self.manager._session.clue_state.revealed_testimony_ids, {"TS-001"})
        state = self.manager.start_investigation(briefing["session_id"], 0)
        self.assertEqual(state["clues"], [
            {key: clue[key] for key in ("id", "title", "canonical_evidence")} for clue in scenario["clues"][:2]
        ])
        public = json.dumps(state, ensure_ascii=False)
        self.assertNotIn("TS-001", public)
        self.assertNotIn(scenario["testimonies"][0]["canonical_text"], public)
        for private_key in ("truthfulness", "contradicts_fact_ids", "fact_ids", "truth", "facts"):
            self.assertNotIn(f'"{private_key}"', public)

    def test_valid_scenario_without_initial_rules_has_no_acquisitions(self):
        scenario = _valid_scenario()
        scenario["disclosure_rules"][0]["conditions"] = {"type": "intent_matches", "intent_ids": ["ask_fixture_1"]}
        with TemporaryDirectory() as directory:
            path = Path(directory) / "scenario.json"
            path.write_text(json.dumps(scenario), encoding="utf-8")
            briefing = self.manager.new_game(path)
        self.assertEqual(self.manager._session.clue_state, ClueState())
        self.assertEqual((briefing["state_version"], briefing["turn_count"], briefing["clues"]), (0, 0, []))
        state = self.manager.start_investigation(briefing["session_id"], 0)
        self.assertEqual(state["clues"], [])
        self.assertEqual(self.manager._session.clue_state, ClueState())

    def test_conversation_and_history_keep_the_same_acquired_evidence(self):
        session_id = self.manager.new_game(_CASE_001)["session_id"]
        before = self.manager.start_investigation(session_id, 0)
        clue_state = self.manager._session.clue_state
        state, _ = self.manager.investigate(session_id, 1, "図書室はどこですか。",
                                            lambda _state, _question: "公開資料をご覧ください。")
        history = self.manager.get_history(session_id, 2)
        self.assertEqual(len(history["entries"]), 1)
        self.assertEqual(state["clues"], before["clues"])
        self.assertEqual(self.manager.get_state(session_id), state)
        self.assertIs(self.manager._session.clue_state, clue_state)

    def test_exact_public_projection_in_each_phase(self):
        briefing = self.manager.new_game(_CASE_001)
        session_id = briefing["session_id"]
        investigation = self.manager.start_investigation(session_id, 0)
        closed = self.manager.close_game(session_id, 1)
        for state in (briefing, investigation, closed):
            with self.subTest(phase=state["phase"]):
                self.assertEqual(set(state), {
                    "session_id", "scenario_id", "phase", "state_version", "turn_count", "title",
                    "public_overview", "location", "background_asset_id", "expression_id", "character", "clues",
                })
                self.assertEqual(set(state["character"]), {"id", "name", "role", "portrait_asset_id"})
                self.assertEqual(state["character"]["id"], "elena")
        self.assertEqual(set(investigation["clues"][0]), {"id", "title", "canonical_evidence"})
        self.assertEqual([clue["id"] for clue in investigation["clues"]], ["CL-001"])
        self.assertEqual(briefing["clues"], [])
        self.assertEqual(closed["clues"], [])

    def test_mutation_of_returned_nested_snapshot_does_not_affect_official_state(self):
        briefing = self.manager.new_game(_CASE_001)
        session_id = briefing["session_id"]
        briefing["clues"].append({"id": "CL-999"})
        briefing["character"]["name"] = "変更後"
        self.assertEqual(self.manager.get_state(session_id)["clues"], [])
        state = self.manager.start_investigation(session_id, 0)
        expected = self.manager.get_state(session_id)
        state["state_version"] = -1
        state["character"]["role"] = "変更後"
        state["clues"][0]["canonical_evidence"] = "変更後"
        state["clues"].clear()
        self.assertEqual(self.manager.get_state(session_id), expected)
