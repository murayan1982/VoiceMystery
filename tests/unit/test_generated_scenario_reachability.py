"""VM-6d turn reachability on copies of the validated generation fixtures."""

from dataclasses import FrozenInstanceError, replace
import json
import unittest
from unittest.mock import patch

from game.clue_state import ClueState, register_clues
from game.disclosure_rules import select_disclosure_candidates
from game.generated_scenario_validation import (
    GeneratedScenarioValidationError, ReachabilityValidatedScenarioCandidate,
    validate_generated_reachability, validate_generated_scenario,
)
from game.scenario_generation import ValidationCategory
from tests.unit.test_generated_scenario_validation import _candidate, _fixture, _raw, _request


def _asked(*ids):
    return {"type": "intent_matches", "intent_ids": list(ids)}


def _seen(clue):
    return {"type": "clue_discovered", "clue_id": clue}


class GeneratedScenarioReachabilityTests(unittest.TestCase):
    def assert_rejected(self, candidate, code, category):
        with self.assertRaises(GeneratedScenarioValidationError) as caught:
            validate_generated_reachability(_request(), candidate)
        error = caught.exception
        self.assertEqual((error.code, error.category, str(error)), (code, category, code))
        return error

    def assert_replay(self, result, expected):
        scenario = result.scenario_data()
        route = result.route
        state = register_clues(scenario, ClueState(), route.initial_clue_ids)
        self.assertEqual(len(route.steps), len(expected))
        for step, (intent, clues) in zip(route.steps, expected):
            self.assertEqual(step.intent_ids, (intent,))
            self.assertEqual(step.clue_ids, clues)
            self.assertEqual(select_disclosure_candidates(scenario, state, step.intent_ids), clues)
            state = register_clues(scenario, state, clues)
        required = {clue["id"] for clue in scenario["clues"] if clue["required"]}
        self.assertTrue(required.issubset(state.discovered_clue_ids))
        return state

    def test_fixture_routes_are_deterministic_and_replayable(self):
        for number, intents in (
            ("002", ("ask_key_record", "ask_audit_records")),
            ("003", ("ask_duty_roster", "ask_equipment_video", "ask_service_order")),
        ):
            with self.subTest(number=number):
                request = _request(number)
                candidate = _candidate(b" \n" + _fixture(number), number=number)
                original = candidate.raw_json
                result = validate_generated_reachability(request, candidate)
                self.assertIsInstance(result, ReachabilityValidatedScenarioCandidate)
                self.assertEqual((result.request_id, result.case_id), (request.request_id, request.case_id))
                self.assertIs(result.raw_json, original)
                self.assertIs(candidate.raw_json, original)
                self.assertEqual(result.route, validate_generated_reachability(request, candidate).route)
                self.assertEqual(result.route.initial_clue_ids, ("CL-001",))
                self.assert_replay(result, [
                    (intent, (f"CL-{index:03d}",)) for index, intent in enumerate(intents, 2)
                ])

    def test_repeated_intent_and_optional_prerequisite(self):
        data = json.loads(_fixture())
        data["clues"][1]["required"] = False
        for rule in data["deduction_rules"].values():
            rule["evidence_clue_ids"] = ["CL-003"]
        data["disclosure_rules"][2]["conditions"] = {
            "all": [_seen("CL-002"), _asked("ask_key_record")],
        }
        result = validate_generated_reachability(_request(), _candidate(_raw(data)))
        self.assert_replay(result, [
            ("ask_key_record", ("CL-002",)), ("ask_key_record", ("CL-003",)),
        ])

    def test_cycle_with_independent_entry_and_overlapping_rules(self):
        data = json.loads(_fixture("003"))
        rules = data["disclosure_rules"]
        rules[1]["conditions"] = _seen("CL-003")
        rules[2]["conditions"] = {"all": [_seen("CL-002"), _asked("ask_duty_roster")]}
        rules[3]["conditions"] = {"any": [_seen("CL-003"), _asked("ask_duty_roster")]}
        rules.extend([
            {"id": "rule_entry", "target_clue_id": "CL-002",
             "conditions": _asked("ask_equipment_video", "ask_duty_roster")},
            {"id": "rule_overlap", "target_clue_id": "CL-002",
             "conditions": _asked("ask_duty_roster")},
        ])
        result = validate_generated_reachability(_request("003"), _candidate(_raw(data), number="003"))
        self.assert_replay(result, [
            ("ask_duty_roster", ("CL-002", "CL-004")), ("ask_duty_roster", ("CL-003",)),
        ])

    def test_turn_limit_and_single_intent_alternative(self):
        for count in (2, 4, 5):
            with self.subTest(count=count):
                data = json.loads(_fixture())
                intents = data["intents"]
                for index in range(2, 24 if count == 5 else count):
                    intents.append(dict(intents[0], id=f"ask_extra_{index}", label=f"質問{index}"))
                ids = [intent["id"] for intent in intents]
                rules = data["disclosure_rules"]
                rules[2]["conditions"] = {"all": [_asked(key) for key in ids[:count]]}
                candidate = _candidate(_raw(data))
                validate_generated_scenario(_request(), candidate)
                code = "single_intent_route_required" if count <= 4 else "unreachable_required_clue_turn_limit"
                with patch("game.scenario_reachability.select_disclosure_candidates",
                           wraps=select_disclosure_candidates) as select:
                    self.assert_rejected(candidate, code, ValidationCategory.REACHABILITY)
                actions = [call.args[2] for call in select.call_args_list]
                self.assertTrue(all(1 <= len(a) <= 4 and len(set(a)) == len(a) for a in actions))
                self.assertEqual(max(map(len, actions)), min(4, count))
                if count == 5:
                    self.assertEqual(sum(len(a) == 4 for a in actions), 10626)
                rules.append({"id": "rule_alternative", "target_clue_id": "CL-003",
                              "conditions": _asked("ask_audit_records")})
                result = validate_generated_reachability(_request(), _candidate(_raw(data)))
                self.assert_replay(result, [
                    ("ask_key_record", ("CL-002",)), ("ask_audit_records", ("CL-003",)),
                ])

    def test_zero_turns_with_unreachable_optional_clue(self):
        data = json.loads(_fixture())
        data["clues"][0]["required"] = False
        rules = data["disclosure_rules"]
        rules.pop(0)
        for rule in rules:
            rule["conditions"] = {"type": "initial"}
        rules.reverse()
        rules.append(dict(rules[0], id="rule_duplicate"))
        with patch("game.scenario_reachability.select_disclosure_candidates") as select:
            result = validate_generated_reachability(_request(), _candidate(_raw(data)))
        select.assert_not_called()
        self.assertEqual(result.route.initial_clue_ids, ("CL-002", "CL-003"))
        self.assert_replay(result, [])

    def test_rejected_before_turn_search(self):
        reference = json.loads(_fixture())
        reference["clues"][0]["fact_ids"] = ["FT-999"]
        cycle = json.loads(_fixture())
        cycle["disclosure_rules"][2]["conditions"] = _seen("CL-003")
        invalid = json.loads(_fixture())
        invalid["world"]["setting"] = "別邸"
        for candidate, code in (
            (_candidate(b"{"), "invalid_json"),
            (_candidate(_raw(reference)), "invalid_reference"),
            (_candidate(_raw(cycle)), "unreachable_cycle"),
            (_candidate(_raw(invalid)), "invalid_generated_world"),
            (replace(_candidate(), request_id="other"), "request_mismatch"),
        ):
            with self.subTest(code=code), patch("game.generated_scenario_validation.find_required_clue_route") as find:
                with self.assertRaises(GeneratedScenarioValidationError) as original:
                    validate_generated_scenario(_request(), candidate)
                self.assert_rejected(candidate, code, original.exception.category)
                find.assert_not_called()

    def test_internal_failures_are_sanitized(self):
        for operation in ("select_disclosure_candidates", "register_clues"):
            with self.subTest(operation=operation), patch(
                "game.scenario_reachability." + operation, side_effect=RuntimeError("private details"),
            ):
                error = self.assert_rejected(
                    _candidate(), "validation_unavailable", ValidationCategory.VALIDATION_UNAVAILABLE,
                )
                self.assertTrue(error.__suppress_context__)
                self.assertNotIn("private details", repr(error))

    def test_immutable_private_result_and_independent_data(self):
        candidate = _candidate()
        result = validate_generated_reachability(_request(), candidate)
        for obj, attr in ((result, "raw_json"), (result.route, "steps"),
                          (result.route.steps[0], "intent_ids")):
            with self.assertRaises(FrozenInstanceError):
                setattr(obj, attr, None)
            self.assertFalse(hasattr(obj, "__dict__"))
            for identifier in ("active_request", "CL-001", "CL-002", "ask_key_record"):
                self.assertNotIn(identifier, repr(obj))
        data = result.scenario_data()
        data["clues"].clear()
        self.assertEqual(result.scenario_data(), json.loads(candidate.raw_json))
