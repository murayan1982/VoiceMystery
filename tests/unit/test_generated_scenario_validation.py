"""VM-6c checks for request binding, common validation, and generated constraints."""

from dataclasses import FrozenInstanceError, replace
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from game.game_session import GameSessionManager
from game.generated_scenario_validation import (
    GeneratedScenarioValidationError, StructurallyValidatedScenarioCandidate,
    validate_generated_scenario,
)
from game.scenario_generation import (
    ScenarioGenerationRequest, UnvalidatedScenarioCandidate, ValidationCategory,
)
from game.scenario_validation import parse_validated_scenario

_ROOT = Path(__file__).resolve().parents[2]
_FIXED_CASE = _ROOT / "scenarios" / "fixed" / "case_001.json"
_FIXTURES = _ROOT / "tests" / "fixtures" / "valid"
_CONDITIONS = {
    "002": {
        "missing_item": "封印された会計監査の手紙", "actor": "主人", "method": "本鍵",
        "motive": "秘密の隠蔽", "location": "鍵付きの箱",
    },
    "003": {
        "missing_item": "展示用の懐中時計", "actor": "執事", "method": "清掃時の入室",
        "motive": "修理", "location": "道具箱",
    },
}
_STRUCTURE = ValidationCategory.STRUCTURE
_CONSTRAINTS = ValidationCategory.REFERENCES_ASSETS_CONSTRAINTS
_REACHABILITY = ValidationCategory.REACHABILITY
_UNAVAILABLE = ValidationCategory.VALIDATION_UNAVAILABLE


def _request(number="002", conditions=None):
    return ScenarioGenerationRequest("active_request", f"CASE-{number}", conditions)


def _fixture(number="002"):
    return (_FIXTURES / f"case_{number}.json").read_bytes()


def _raw(scenario):
    return json.dumps(scenario, ensure_ascii=False).encode("utf-8")


def _candidate(raw_json=None, *, number="002"):
    return UnvalidatedScenarioCandidate(
        "active_request", f"CASE-{number}", _fixture(number) if raw_json is None else raw_json,
    )


class GeneratedScenarioValidationTests(unittest.TestCase):
    def assert_rejected(self, request, candidate, code, category):
        with self.assertRaises(GeneratedScenarioValidationError) as caught:
            validate_generated_scenario(request, candidate)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(caught.exception.category, category)
        self.assertEqual(str(caught.exception), code)
        return caught.exception

    def assert_specific_rejection(self, scenario, code, *, conditions=None, category=_CONSTRAINTS):
        raw = _raw(scenario)
        parse_validated_scenario(raw)  # Reach the generated constraint, not a common validation failure.
        self.assert_rejected(_request(conditions=conditions), _candidate(raw), code, category)

    def test_fixtures_and_omitted_conditions(self):
        """GSV-01–03, GSV-06."""
        for number, actor in (("002", "owner"), ("003", "butler")):
            with self.subTest(number=number):
                result = validate_generated_scenario(_request(number), _candidate(number=number))
                self.assertEqual(result.case_id, f"CASE-{number}")
                self.assertEqual(result.request_id, "active_request")
                self.assertEqual(result.scenario_data()["truth"]["actor_id"], actor)

    def test_one_or_all_explicit_conditions(self):
        """GSV-04–05."""
        for number, all_conditions in _CONDITIONS.items():
            for conditions in ({"actor": all_conditions["actor"]}, all_conditions):
                with self.subTest(number=number, condition_count=len(conditions)):
                    result = validate_generated_scenario(_request(number, conditions), _candidate(number=number))
                    self.assertEqual(result.case_id, f"CASE-{number}")

    def test_elena_can_be_the_actor(self):
        """GSV-07."""
        data = json.loads(_fixture())
        data["truth"]["actor_id"] = "elena"
        result = validate_generated_scenario(_request(conditions={"actor": "エレナ"}), _candidate(_raw(data)))
        self.assertEqual(result.scenario_data()["truth"]["actor_id"], "elena")

    def test_same_source_bytes_reach_common_validator(self):
        """GSV-08."""
        raw = b" \n" + _fixture()
        with patch("game.generated_scenario_validation.parse_validated_scenario",
                   wraps=parse_validated_scenario) as parse:
            result = validate_generated_scenario(_request(), _candidate(raw))
        parse.assert_called_once()
        self.assertIs(parse.call_args.args[0], raw)
        self.assertIs(result.raw_json, raw)

    def test_wrong_envelope_is_rejected_before_common_validator(self):
        """GSV-09–10, GSV-12–14."""
        candidate = _candidate()
        for request, value, code in (
            (_request(), replace(candidate, request_id="cancelled_request"), "request_mismatch"),
            (_request(), replace(candidate, case_id="CASE-003"), "request_mismatch"),
            (_request(), replace(candidate, case_id="CASE-001"), "request_mismatch"),
            (object(), candidate, "invalid_generation_request"),
            (_request(), object(), "invalid_generation_candidate"),
            (_request(), replace(candidate, raw_json=bytearray(candidate.raw_json)), "invalid_generation_candidate"),
            (_request(), replace(candidate, raw_json="{}"), "invalid_generation_candidate"),
        ):
            with self.subTest(code=code), patch("game.generated_scenario_validation.parse_validated_scenario") as parse:
                self.assert_rejected(request, value, code, _UNAVAILABLE)
                parse.assert_not_called()

    def test_json_case_id_mismatch_and_fixed_case_reuse(self):
        """GSV-11, GSV-15."""
        for raw in (_fixture("003"), _FIXED_CASE.read_bytes()):
            with self.subTest():
                parse_validated_scenario(raw)
                self.assert_rejected(_request(), _candidate(raw), "case_id_mismatch", _CONSTRAINTS)

    def test_structure_failure_preserves_common_error_codes(self):
        """GSV-16–20, GSV-23, GSV-52."""
        unknown = json.loads(_fixture())
        unknown["request_id"] = "active_request"
        points = json.loads(_fixture())
        points["deduction_rules"]["actor"]["points"] = 24
        for raw, code in (
            (b"{", "invalid_json"),
            (b'{"schema_version":"1.0","schema_version":"1.0"}', "duplicate_key"),
            (b" " * 131_073, "size_limit"),
            (b"\xff", "invalid_encoding"),
            (b"\xef\xbb\xbf" + _fixture(), "invalid_encoding"),
            (_raw(unknown), "invalid_structure"),
            (_raw(points), "invalid_structure"),
            (_fixture().replace(b'"1.0"', b'"2.0"', 1), "unsupported_version"),
        ):
            with self.subTest(code=code):
                self.assert_rejected(_request(), _candidate(raw), code, _STRUCTURE)

    def test_reference_failure_preserves_common_error_codes(self):
        """GSV-21–22, GSV-24, GSV-52."""
        for code, path, value in (
            ("invalid_reference", ("clues", 0, "fact_ids"), ["FT-999"]),
            ("unregistered_asset", ("world", "background_asset_id"), "bg_unknown"),
            ("invalid_evidence", ("clues", 1, "required"), False),
        ):
            with self.subTest(code=code):
                data = json.loads(_fixture())
                target = data
                for part in path[:-1]:
                    target = target[part]
                target[path[-1]] = value
                error = self.assert_rejected(_request(), _candidate(_raw(data)), code, _CONSTRAINTS)
                self.assertEqual(error.reference_diagnostic, "clue_fact" if code == "invalid_reference" else None)

    def test_deduction_rules_reject_undefined_and_optional_evidence(self):
        for number in ("002", "003"):
            fixture = json.loads(_fixture(number))
            for field in fixture["deduction_rules"]:
                for kind in ("undefined", "optional"):
                    with self.subTest(number=number, field=field, kind=kind):
                        data = json.loads(_fixture(number))
                        rule = data["deduction_rules"][field]
                        if kind == "undefined":
                            rule["evidence_clue_ids"].append("CL-999")
                        else:
                            clue_id = rule["evidence_clue_ids"][0]
                            next(c for c in data["clues"] if c["id"] == clue_id)["required"] = False
                        error = self.assert_rejected(_request(number), _candidate(_raw(data), number=number),
                                                     "invalid_evidence", _CONSTRAINTS)
                        self.assertIsNone(error.reference_diagnostic)

    def test_common_reachability_and_cycle_errors(self):
        """GSV-25, GSV-52."""
        data = json.loads(_fixture())
        data["disclosure_rules"].pop()  # CL-003 remains required.
        self.assert_rejected(_request(), _candidate(_raw(data)), "unreachable_required_clue", _REACHABILITY)
        data["disclosure_rules"].append({
            "id": "rule_cycle", "target_clue_id": "CL-003",
            "conditions": {"type": "clue_discovered", "clue_id": "CL-003"},
        })
        self.assert_rejected(_request(), _candidate(_raw(data)), "unreachable_cycle", _REACHABILITY)

    def test_generated_source_and_world(self):
        """GSV-26–28."""
        for parent, key, value, code in (
            ("metadata", "source", "fixed", "invalid_generated_source"),
            ("world", "setting", "別邸", "invalid_generated_world"),
            ("world", "location", "図書室", "invalid_generated_world"),
        ):
            with self.subTest(key=key):
                data = json.loads(_fixture())
                data[parent][key] = value
                self.assert_specific_rejection(data, code)

    def test_wrong_registered_assets_still_fail_generated_constraints(self):
        """Common registration cannot widen the generated stage or Elena portrait."""
        for key, registered, container, field, value, code in (
            ("BACKGROUND_ASSET_IDS", {"bg_other"}, "world", "background_asset_id", "bg_other",
             "invalid_generated_world"),
            ("PORTRAIT_ASSET_IDS", {"portrait_other"}, "characters", "portrait_asset_id", "portrait_other",
             "invalid_generated_characters"),
        ):
            with self.subTest(key=key), patch(f"game.scenario_assets.{key}", registered):
                data = json.loads(_fixture())
                item = data[container] if container == "world" else data[container][0]
                item[field] = value
                self.assert_specific_rejection(data, code)

    def test_wrong_interactive_id_or_name_and_noninteractive_portrait(self):
        """GSV-29–30, GSV-32."""
        data = json.loads(_fixture())
        elena, owner, _ = data["characters"]
        elena["interactive"] = False
        owner["interactive"] = True
        owner["portrait_asset_id"] = elena.pop("portrait_asset_id")
        self.assert_specific_rejection(data, "invalid_generated_characters")

        data = json.loads(_fixture())
        data["characters"][0]["name"] = "別名"
        self.assert_specific_rejection(data, "invalid_generated_characters")

        data = json.loads(_fixture())
        data["characters"][1]["portrait_asset_id"] = "portrait_elena_normal"
        self.assert_specific_rejection(data, "invalid_generated_characters")

    def test_one_character_gets_generated_count_error(self):
        """GSV-31."""
        data = json.loads(_fixture())
        data["characters"] = data["characters"][:1]
        data["deduction_vocabulary"]["actor"] = data["deduction_vocabulary"]["actor"][:1]
        data["truth"]["actor_id"] = "elena"
        for testimony in data["testimonies"]:
            testimony["speaker_id"] = "elena"
        self.assert_specific_rejection(data, "invalid_generated_characters")

    def test_zero_and_all_initial_clues(self):
        """GSV-33–34."""
        data = json.loads(_fixture())
        data["disclosure_rules"][0]["conditions"] = {"type": "intent_matches", "intent_ids": ["ask_key_record"]}
        self.assert_specific_rejection(data, "invalid_initial_clues")
        for rule in data["disclosure_rules"]:
            rule["conditions"] = {"type": "initial"}
        self.assert_specific_rejection(data, "invalid_initial_clues")

    def test_duplicate_initial_targets_count_once(self):
        """GSV-35."""
        data = json.loads(_fixture())
        for index in range(len(data["clues"])):
            data["disclosure_rules"].append({
                "id": f"rule_initial_duplicate_{index}", "target_clue_id": "CL-001",
                "conditions": {"type": "initial"},
            })
        result = validate_generated_scenario(_request(), _candidate(_raw(data)))
        self.assertEqual(result.case_id, "CASE-002")

    def test_each_explicit_condition_rejects_a_different_value(self):
        """GSV-36–40."""
        for key in _CONDITIONS["002"]:
            with self.subTest(key=key):
                self.assert_rejected(
                    _request(conditions={key: "別の名称"}), _candidate(), "generation_condition_mismatch", _CONSTRAINTS,
                )

    def test_partial_alias_id_wrong_candidate_and_whitespace_do_not_match(self):
        """GSV-41–45."""
        for key, value in (
            ("missing_item", "手紙"), ("missing_item", "封印された"),
            ("actor", "owner"), ("method", "main_key"), ("method", "予備鍵"),
            ("location", "鍵付きの箱 "), ("location", " 鍵付きの箱"), ("location", "鍵つきの箱"),
        ):
            with self.subTest(key=key, value=value):
                self.assert_rejected(
                    _request(conditions={key: value}), _candidate(), "generation_condition_mismatch", _CONSTRAINTS,
                )
        data = json.loads(_fixture())
        method = next(opt for opt in data["deduction_vocabulary"]["method"] if opt["id"] == "main_key")
        method["aliases"].append("主要鍵")
        self.assert_specific_rejection(data, "generation_condition_mismatch", conditions={"method": "主要鍵"})

        method["label"] = "Key A"
        self.assert_specific_rejection(data, "generation_condition_mismatch", conditions={"method": "key a"})
        self.assert_specific_rejection(data, "generation_condition_mismatch", conditions={"method": "Ｋｅｙ Ａ"})
        # The actor's character name is the formal name, even when the vocabulary label differs.
        data["deduction_vocabulary"]["actor"][1]["label"] = "管理者"
        self.assert_specific_rejection(data, "generation_condition_mismatch", conditions={"actor": "管理者"})
        validate_generated_scenario(_request(conditions={"actor": "主人"}), _candidate(_raw(data)))

    def test_one_wrong_condition_among_five_rejects_candidate(self):
        """GSV-46."""
        conditions = _CONDITIONS["003"] | {"location": "展示棚"}
        self.assert_rejected(
            _request("003", conditions), _candidate(number="003"), "generation_condition_mismatch", _CONSTRAINTS,
        )

    def test_result_is_distinct_immutable_and_returns_fresh_data(self):
        """GSV-47–49, GSV-54."""
        request = _request(conditions={"actor": "主人"})
        candidate = _candidate()
        original = candidate.raw_json
        result = validate_generated_scenario(request, candidate)
        self.assertIsInstance(result, StructurallyValidatedScenarioCandidate)
        self.assertNotIsInstance(result, UnvalidatedScenarioCandidate)
        self.assertEqual(result, validate_generated_scenario(request, candidate))
        contents = result.scenario_data()
        contents["truth"]["summary"] = "changed"
        contents["clues"][0]["fact_ids"].clear()
        self.assertEqual(result.scenario_data(), json.loads(original))
        self.assertEqual(dict(request.conditions), {"actor": "主人"})
        self.assertIs(candidate.raw_json, original)
        self.assertEqual((candidate.request_id, candidate.case_id), ("active_request", "CASE-002"))
        with self.assertRaises(FrozenInstanceError):
            result.raw_json = b"{}"
        self.assertNotIn(json.loads(original)["truth"]["summary"], repr(result))
        self.assertNotIn("active_request", repr(result))

    def test_validation_has_no_game_state_or_provider_side_effects(self):
        """GSV-50, GSV-53."""
        manager = GameSessionManager()
        briefing = manager.new_game(_FIXED_CASE)
        before = manager.start_investigation(briefing["session_id"], briefing["state_version"])
        session = manager._session
        with (
            patch("bridge.text_conversation.FrameworkTextProvider.generate") as provider,
            patch("bridge.framework_runtime.FrameworkRuntime._text_session") as sdk,
            patch("bridge.framework_runtime.FrameworkRuntime._load_framework") as fw,
            patch("bridge.text_conversation.load_config") as config,
            patch("socket.socket") as network,
        ):
            validate_generated_scenario(_request(), _candidate())
            self.assert_rejected(
                _request(conditions={"actor": "執事"}), _candidate(), "generation_condition_mismatch", _CONSTRAINTS,
            )
            for hook in (provider, sdk, fw, config, network):
                hook.assert_not_called()
        self.assertIs(manager._session, session)
        self.assertEqual(manager.get_state(before["session_id"]), before)

    def test_error_redaction_and_internal_failure_category(self):
        """GSV-51–52."""
        token = "synthetic-secret-value"
        data = json.loads(_fixture())
        raw = _raw(data)
        error = self.assert_rejected(
            _request(conditions={"motive": token}), _candidate(raw), "generation_condition_mismatch", _CONSTRAINTS,
        )
        with patch("game.generated_scenario_validation.parse_validated_scenario", side_effect=RuntimeError(token)):
            internal = self.assert_rejected(_request(), _candidate(raw), "validation_unavailable", _UNAVAILABLE)
        for exc in (error, internal):
            for sensitive in (token, data["truth"]["summary"], str(_ROOT)):
                self.assertNotIn(sensitive, repr(exc))
        self.assertTrue(internal.__suppress_context__)
