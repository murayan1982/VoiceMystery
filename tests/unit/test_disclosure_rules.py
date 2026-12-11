"""Exercise turn-start disclosure rules on CASE 001 and validated fixtures."""

from copy import deepcopy
import json
from pathlib import Path
import unittest

from game.clue_state import ClueState, register_clues
from game.disclosure_rules import DisclosureRuleError, select_disclosure_candidates
from game.game_session import GameSessionManager
from game.scenario_validation import load_validated_scenario, parse_validated_scenario
from tests.unit.test_scenario_schema import _intent
from tests.unit.test_scenario_validation import _asked, _rule, _seen, _valid_scenario

_CASE_001 = Path(__file__).resolve().parents[2] / "scenarios" / "fixed" / "case_001.json"


def _validated(data):
    return parse_validated_scenario(json.dumps(data).encode("utf-8"))


class DisclosureRuleTests(unittest.TestCase):
    def setUp(self):
        self.case = load_validated_scenario(_CASE_001)
        self.initial = register_clues(self.case, ClueState(), ("CL-001",))

    def test_case_001_key_and_alibi_depend_on_confirmed_clues(self):
        self.assertEqual(select_disclosure_candidates(self.case, self.initial, ("ask_key",)), ("CL-002",))
        self.assertEqual(select_disclosure_candidates(self.case, self.initial, ("ask_study_access",)), ("CL-002",))
        self.assertEqual(select_disclosure_candidates(self.case, self.initial, ("ask_alibi",)), ())
        with_key = register_clues(self.case, self.initial, ("CL-002",))
        self.assertEqual(select_disclosure_candidates(self.case, with_key, ("ask_alibi",)), ("CL-003",))

    def test_case_001_multi_intent_does_not_chain_within_a_turn(self):
        intents = ("ask_key", "ask_alibi", "ask_library")
        self.assertEqual(select_disclosure_candidates(self.case, self.initial, intents), ("CL-002",))
        after_key = register_clues(self.case, self.initial, ("CL-002",))
        self.assertEqual(select_disclosure_candidates(self.case, after_key, intents), ("CL-003",))
        after_alibi = register_clues(self.case, after_key, ("CL-003",))
        self.assertEqual(select_disclosure_candidates(self.case, after_alibi, intents), ("CL-005",))

    def test_case_001_owner_or_sale_is_independent_of_key_evidence(self):
        for intent in ("ask_owner", "ask_sale"):
            with self.subTest(intent=intent):
                self.assertEqual(select_disclosure_candidates(self.case, self.initial, (intent,)), ("CL-004",))

    def test_initial_rules_do_not_make_candidates_in_investigation(self):
        self.assertEqual(select_disclosure_candidates(self.case, ClueState(), ()), ())
        self.assertEqual(select_disclosure_candidates(self.case, ClueState(), ("ask_key",)), ("CL-002",))

    def test_nested_all_and_any_require_both_or_accept_an_alternative(self):
        data = _valid_scenario()
        data["intents"].append(_intent(2))
        data["disclosure_rules"][1]["conditions"] = {
            "any": [{"all": [_seen(1), _asked()]}, _asked("ask_fixture_2")],
        }
        data = _validated(data)
        acquired = register_clues(data, ClueState(), ("CL-001",))
        self.assertEqual(select_disclosure_candidates(data, ClueState(), ("ask_fixture_1",)), ())
        self.assertEqual(select_disclosure_candidates(data, acquired, ()), ())
        self.assertEqual(select_disclosure_candidates(data, acquired, ("ask_fixture_1",)), ("CL-002",))
        self.assertEqual(select_disclosure_candidates(data, ClueState(), ("ask_fixture_2",)), ("CL-002",))

    def test_multiple_rules_are_or_and_candidates_follow_clue_array_order(self):
        data = _valid_scenario()
        data["intents"].append(_intent(2))
        data["disclosure_rules"][2]["conditions"] = _asked("ask_fixture_2")
        data["disclosure_rules"].append(_rule(4, 2, _asked("ask_fixture_2")))
        data["clues"].reverse()
        data = _validated(data)
        self.assertEqual(select_disclosure_candidates(data, ClueState(), ("ask_fixture_1",)), ("CL-002",))
        self.assertEqual(select_disclosure_candidates(data, ClueState(), ("ask_fixture_2",)), ("CL-003", "CL-002"))
        both = ("ask_fixture_1", "ask_fixture_2")
        self.assertEqual(select_disclosure_candidates(data, ClueState(), both), ("CL-003", "CL-002"))
        acquired = register_clues(data, ClueState(), ("CL-002",))
        self.assertEqual(select_disclosure_candidates(data, acquired, both), ("CL-003",))

    def test_empty_intents_allow_clue_only_conditions_but_not_intent_matches(self):
        data = _valid_scenario()
        data["disclosure_rules"][1]["conditions"] = _seen(1)
        data["disclosure_rules"][2]["conditions"] = _asked()
        data = _validated(data)
        self.assertEqual(select_disclosure_candidates(data, ClueState(), ()), ())
        acquired = register_clues(data, ClueState(), ("CL-001",))
        self.assertEqual(select_disclosure_candidates(data, acquired, ()), ("CL-002",))

    def test_invalid_intents_reject_whole_request_and_four_are_allowed(self):
        for invalid in (("ask_key", "ask_unknown"), ("ask_key", 1), ("ask_key", True), ("ask_key", []),
                        ("ask_key", None), ("ask_key", "ask_key"), ["ask_key"],
                        ("ask_key", "ask_alibi", "ask_library", "ask_sale", "ask_owner")):
            with self.subTest(invalid=invalid):
                with self.assertRaises(DisclosureRuleError) as raised:
                    select_disclosure_candidates(self.case, self.initial, invalid)
                self.assertEqual(raised.exception.code, "invalid_intent_ids")
                self.assertEqual(str(raised.exception), "The disclosure intent IDs are invalid.")
        self.assertEqual(select_disclosure_candidates(
            self.case, self.initial, ("ask_key", "ask_alibi", "ask_library", "ask_owner"),
        ), ("CL-002", "CL-004"))

    def test_repeatable_selection_does_not_mutate_scenario_or_acquisitions(self):
        scenario_before = deepcopy(self.case)
        state_before = deepcopy(self.initial)
        for _ in range(2):
            self.assertEqual(select_disclosure_candidates(self.case, self.initial, ("ask_key",)), ("CL-002",))
        self.assertEqual(self.case, scenario_before)
        self.assertEqual(self.initial, state_before)

    def test_evaluating_the_frozen_session_data_leaves_session_unchanged(self):
        manager = GameSessionManager()
        session_id = manager.new_game(_CASE_001)["session_id"]
        before = manager.start_investigation(session_id, 0)
        session = manager._session
        history = manager.get_history(session_id, 1)
        self.assertEqual(select_disclosure_candidates(session.scenario, session.clue_state, ("ask_owner",)), ("CL-004",))
        self.assertIs(manager._session, session)
        self.assertEqual(manager.get_state(session_id), before)
        self.assertEqual(manager.get_history(session_id, 1), history)
