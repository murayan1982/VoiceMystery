"""VM-3c scenario reference and reachability tests."""

from pathlib import Path
import unittest
from unittest.mock import patch

from game import scenario_assets
from game.scenario_schema import ScenarioSchemaError, load_scenario, parse_scenario
from game.scenario_validation import (
    ScenarioValidationError,
    _clue_rounds,
    load_validated_scenario,
    parse_validated_scenario,
)
from tests.unit.test_scenario_schema import _assign, _encode, _scenario

_CASE_001 = Path(__file__).resolve().parents[2] / "scenarios" / "fixed" / "case_001.json"


def _seen(number):
    return {"type": "clue_discovered", "clue_id": f"CL-{number:03d}"}


def _asked(*ids):
    return {"type": "intent_matches", "intent_ids": list(ids) or ["ask_fixture_1"]}


def _rule(number, target, condition):
    return {
        "id": f"rule_fixture_{number}",
        "target_clue_id": f"CL-{target:03d}",
        "conditions": condition,
    }


def _valid_scenario():
    data = _scenario()
    data["world"]["background_asset_id"] = "bg_manor_study"
    data["characters"][0]["portrait_asset_id"] = "portrait_elena_normal"
    data["disclosure_rules"].extend([_rule(2, 2, _asked()), _rule(3, 3, _seen(2))])
    data["clues"][0]["testimony_ids"] = ["TS-001"]
    return data


class ScenarioValidationTests(unittest.TestCase):
    def assert_rejected(self, scenario, code):
        data = _encode(scenario)
        self.assertEqual(parse_scenario(data), scenario)
        with self.assertRaises(ScenarioValidationError) as raised:
            parse_validated_scenario(data)
        self.assertEqual(raised.exception.code, code)
        return raised.exception

    def test_valid_case_001_loads_unchanged_and_reaches_every_clue(self):
        scenario = load_validated_scenario(_CASE_001)
        self.assertEqual(scenario, load_scenario(_CASE_001))
        rounds = list(_clue_rounds(scenario["disclosure_rules"]))
        self.assertEqual(rounds, [{"CL-001"}, {"CL-002", "CL-004"}, {"CL-003"}, {"CL-005"}])
        self.assertEqual(set().union(*rounds), {clue["id"] for clue in scenario["clues"]})

    def test_parse_returns_scenario_without_changes(self):
        scenario = _valid_scenario()
        scenario["metadata"]["source"] = "generated"
        self.assertEqual(parse_validated_scenario(_encode(scenario)), scenario)

    def test_both_entry_points_propagate_the_original_schema_exception(self):
        for function, schema_entry, argument, code in (
            (parse_validated_scenario, "parse_scenario", b"[", "invalid_json"),
            (load_validated_scenario, "load_scenario", _CASE_001, "read_error"),
        ):
            with self.subTest(entry=schema_entry):
                original = ScenarioSchemaError(code)
                with patch(f"game.scenario_validation.{schema_entry}", side_effect=original) as entry:
                    with self.assertRaises(ScenarioSchemaError) as raised:
                        function(argument)
                entry.assert_called_once_with(argument)
                self.assertIs(raised.exception, original)
                self.assertEqual(raised.exception.code, code)
        with self.assertRaises(ScenarioSchemaError) as raised:
            parse_validated_scenario(b"[")
        self.assertEqual(raised.exception.code, "invalid_json")

    def test_unresolved_references_rejected_for_each_kind(self):
        for path, value, diagnostic in (
            (("truth", "actor_id"), "unknown_person", "actor"),
            (("testimonies", 0, "speaker_id"), "unknown_person", "speaker"),
            (("testimonies", 0, "contradicts_fact_ids"), ["FT-099"], "contradiction_fact"),
            (("clues", 0, "fact_ids"), ["FT-099"], "clue_fact"),
            (("clues", 0, "testimony_ids"), ["TS-099"], "clue_testimony"),
            (("disclosure_rules", 1, "target_clue_id"), "CL-099", "disclosure_target"),
            (("disclosure_rules", 2, "conditions"), _seen(99), "condition_clue"),
            (("disclosure_rules", 2, "conditions"), _asked("ask_fixture_1", "ask_unknown"), "condition_intent"),
        ):
            with self.subTest(path=path):
                scenario = _valid_scenario()
                scenario["testimonies"][0].update(truthfulness="false", contradicts_fact_ids=["FT-001"])
                _assign(scenario, path, value)
                error = self.assert_rejected(scenario, "invalid_reference")
                self.assertEqual(error.reference_diagnostic, diagnostic)
                self.assertEqual(str(error), "A scenario reference is unresolved.")

    def test_first_reference_failure_wins(self):
        scenario = _valid_scenario()
        original = _valid_scenario()
        testimony = scenario["testimonies"][0]
        testimony.update(speaker_id="unknown_person", contradicts_fact_ids=["FT-099"])
        clue = scenario["clues"][0]
        clue.update(fact_ids=["FT-099"], testimony_ids=["TS-099"])
        rule = scenario["disclosure_rules"][1]
        rule["conditions"] = {"any": [_asked(), {"all": [_asked("ask_unknown"), _seen(99)]}]}
        for expected, item, key, value in (
            ("speaker", testimony, "speaker_id", original["testimonies"][0]["speaker_id"]),
            ("contradiction_fact", testimony, "contradicts_fact_ids", original["testimonies"][0]["contradicts_fact_ids"]),
            ("clue_fact", clue, "fact_ids", original["clues"][0]["fact_ids"]),
            ("clue_testimony", clue, "testimony_ids", original["clues"][0]["testimony_ids"]),
        ):
            self.assertEqual(self.assert_rejected(scenario, "invalid_reference").reference_diagnostic, expected)
            item[key] = value
        self.assertEqual(self.assert_rejected(scenario, "invalid_reference").reference_diagnostic, "condition_intent")
        rule["conditions"]["any"][1]["all"].reverse()
        self.assertEqual(self.assert_rejected(scenario, "invalid_reference").reference_diagnostic, "condition_clue")

    def test_invalid_reference_in_unneeded_nested_alternative_is_rejected(self):
        for bad_leaf in (_seen(99), _asked("ask_unknown")):
            with self.subTest(condition=bad_leaf):
                scenario = _valid_scenario()
                scenario["disclosure_rules"][1]["conditions"] = {
                    "any": [_asked(), {"all": [_seen(1), bad_leaf]}],
                }
                self.assert_rejected(scenario, "invalid_reference")

    def test_actor_vocabulary_must_match_character_set(self):
        scenario = _valid_scenario()
        scenario["deduction_vocabulary"]["actor"].append(
            {"id": "outsider", "label": "別の候補", "aliases": []},
        )
        self.assert_rejected(scenario, "invalid_vocabulary")

    def test_truth_must_be_registered_in_the_matching_vocabulary(self):
        for category in ("actor", "method", "motive", "location"):
            with self.subTest(category=category):
                scenario = _valid_scenario()
                if category == "actor":
                    scenario["characters"].append(dict(scenario["characters"][0], id="helper", interactive=False))
                    scenario["truth"]["actor_id"] = "helper"
                else:
                    scenario["truth"][f"{category}_id"] = "third"
                    other_category = "method" if category != "method" else "motive"
                    scenario["deduction_vocabulary"][other_category][0]["id"] = "third"
                self.assert_rejected(scenario, "invalid_vocabulary")

    def test_testimony_contradiction_requirements_for_each_truthfulness(self):
        for truthfulness, bad, good in (
            ("true", ["FT-001"], []), ("false", [], ["FT-001"]), ("mixed", [], ["FT-001"]),
        ):
            with self.subTest(truthfulness=truthfulness):
                scenario = _valid_scenario()
                testimony = scenario["testimonies"][0]
                testimony.update(truthfulness=truthfulness, contradicts_fact_ids=bad)
                self.assert_rejected(scenario, "invalid_testimony")
                testimony["contradicts_fact_ids"] = good
                self.assertEqual(parse_validated_scenario(_encode(scenario)), scenario)

    def test_unregistered_background_and_portrait_rejected(self):
        for path, asset in (
            (("world", "background_asset_id"), "bg_unknown"),
            (("characters", 0, "portrait_asset_id"), "portrait_unknown"),
        ):
            with self.subTest(path=path):
                scenario = _valid_scenario()
                _assign(scenario, path, asset)
                self.assert_rejected(scenario, "unregistered_asset")

    def test_portrait_registration_applies_to_noninteractive_characters(self):
        scenario = _valid_scenario()
        scenario["characters"].append(dict(scenario["characters"][0], id="helper", interactive=False))
        scenario["deduction_vocabulary"]["actor"].append({"id": "helper", "label": "助手", "aliases": []})
        scenario["characters"][1]["portrait_asset_id"] = "portrait_unknown"
        self.assert_rejected(scenario, "unregistered_asset")
        del scenario["characters"][1]["portrait_asset_id"]
        self.assertEqual(parse_validated_scenario(_encode(scenario)), scenario)

    def test_registries_do_not_allow_ids_registered_only_under_the_other_kind(self):
        scenario = _valid_scenario()
        # Prefixes are checked by VM-3a. Swap registrations to isolate the VM-3c check.
        for actual, other, asset in (
            ("BACKGROUND_ASSET_IDS", "PORTRAIT_ASSET_IDS", "bg_manor_study"),
            ("PORTRAIT_ASSET_IDS", "BACKGROUND_ASSET_IDS", "portrait_elena_normal"),
        ):
            with (
                self.subTest(kind=actual),
                patch.object(scenario_assets, actual, frozenset()),
                patch.object(scenario_assets, other, getattr(scenario_assets, other) | {asset}),
            ):
                self.assert_rejected(scenario, "unregistered_asset")

    def test_wrong_asset_prefix_propagates_schema_error(self):
        scenario = _valid_scenario()
        scenario["world"]["background_asset_id"] = "portrait_elena_normal"
        with self.assertRaises(ScenarioSchemaError) as raised:
            parse_validated_scenario(_encode(scenario))
        self.assertEqual(raised.exception.code, "invalid_structure")

    def test_evidence_must_reference_defined_required_clues(self):
        for invalid in ("CL-099", "CL-003"):
            with self.subTest(clue=invalid):
                scenario = _valid_scenario()
                scenario["clues"][2]["required"] = False
                scenario["deduction_rules"]["location"]["evidence_clue_ids"] = ["CL-001", invalid]
                self.assert_rejected(scenario, "invalid_evidence")

    def test_disconnected_cycle_rejected_even_when_all_members_optional(self):
        scenario = _valid_scenario()
        for clue in scenario["clues"][1:]:
            clue["required"] = False
        scenario["disclosure_rules"][1]["conditions"] = _seen(3)
        self.assert_rejected(scenario, "unreachable_cycle")

    def test_self_cycle_has_priority_over_standalone_required_unreachable(self):
        scenario = _valid_scenario()
        scenario["disclosure_rules"][1:] = [_rule(2, 2, _seen(2))]
        self.assert_rejected(scenario, "unreachable_cycle")

    def test_required_clue_without_acquisition_rule_rejected(self):
        scenario = _valid_scenario()
        scenario["disclosure_rules"].pop()
        self.assert_rejected(scenario, "unreachable_required_clue")

    def test_optional_clue_without_acquisition_rule_accepted(self):
        scenario = _valid_scenario()
        scenario["clues"][2]["required"] = False
        scenario["disclosure_rules"].pop()
        self.assertEqual(parse_validated_scenario(_encode(scenario)), scenario)

    def test_nested_alternative_and_multiple_rules_break_cycle_in_rounds(self):
        scenario = _valid_scenario()
        rules = scenario["disclosure_rules"]
        rules[1]["conditions"] = _seen(3)
        rules.append(_rule(4, 2, {"all": [_seen(1), {"any": [_seen(3), _asked()]}]}))
        self.assertEqual(parse_validated_scenario(_encode(scenario)), scenario)
        self.assertEqual(list(_clue_rounds(rules)), [{"CL-001"}, {"CL-002"}, {"CL-003"}])

    def test_satisfied_alternative_does_not_leave_a_residual_cycle(self):
        scenario = _valid_scenario()
        for clue in scenario["clues"][1:]:
            clue["required"] = False
        scenario["disclosure_rules"][1:] = [
            _rule(2, 2, {"all": [{"any": [_seen(2), _asked()]}, _seen(3)]}),
        ]
        self.assertEqual(parse_validated_scenario(_encode(scenario)), scenario)
        self.assertEqual(list(_clue_rounds(scenario["disclosure_rules"])), [{"CL-001"}])

    def test_local_validation_precedes_reachability_and_errors_hide_values(self):
        scenario = _valid_scenario()
        scenario["disclosure_rules"][1]["conditions"] = _seen(2)
        messages = []
        for actor in ("unknown_first", "unknown_second"):
            scenario["truth"]["actor_id"] = actor
            error = self.assert_rejected(scenario, "invalid_reference")
            self.assertNotIn(actor, str(error))
            self.assertNotIn(scenario["truth"]["summary"], str(error))
            messages.append(str(error))
        self.assertEqual(messages[0], messages[1])
