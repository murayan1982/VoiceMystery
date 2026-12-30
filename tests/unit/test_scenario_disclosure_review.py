"""Offline disclosure review checks with scripted results and real evidence projection."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import FrozenInstanceError
import json
from pathlib import Path
from threading import Event
import unittest
from unittest.mock import patch

from bridge.framework_runtime import _TEXT_SYSTEM_PROMPTS
from bridge.provider_contract import LLMRole, ProviderResult, ResultStatus
from game.game_session import GameSessionManager
from game.generated_scenario_validation import GeneratedScenarioValidationError
from game.scenario_disclosure_review import DisclosureValidatedScenarioCandidate, validate_generated_disclosure
from game.scenario_generation import ScenarioGenerationError, ValidationCategory
from tests.fakes.fake_llm import FakeLLM
from tests.fakes.scripted_response import ResponseGate, ScriptedResponse
from tests.unit.test_generated_scenario_validation import _candidate, _fixture, _raw, _request
from tests.unit.test_scenario_fairness_review import _OK, _fair, _unfair

_ROLE = LLMRole.SCENARIO_REVIEWER
_CLEAR = '{"verdict":"clear","findings":[]}'


def _response(value):
    return ScriptedResponse(ResultStatus.SUCCESS, json.dumps(value))


def _leak(*refs, code="internal_information_disclosure"):
    return {"verdict": "leak", "findings": [{"code": code, "references": list(refs)}]}


class DisclosureReviewTests(unittest.TestCase):
    def setUp(self):
        self.events = []

    @contextmanager
    def open_provider(self):
        self.events.append("open")
        try:
            yield self.fake
        finally:
            self.events.append("close")

    def review(self, text=_CLEAR, number="002", candidate=None, fair=None, cancelled=None):
        self.events.clear()
        self.fake = FakeLLM({_ROLE: [_OK, _response(fair or _fair(number)),
                                    ScriptedResponse(ResultStatus.SUCCESS, text)]})
        return validate_generated_disclosure(
            _request(number), candidate or _candidate(number=number), self.open_provider, cancelled=cancelled,
        )

    def payload(self):
        return json.loads(self.fake.calls[-1].prompt)

    def reject(self, text, code="validation_unavailable", category=ValidationCategory.VALIDATION_UNAVAILABLE,
               **kwargs):
        with self.assertRaises(GeneratedScenarioValidationError) as caught:
            self.review(text, **kwargs)
        error = caught.exception
        self.assertEqual((error.code, error.category, str(error)), (code, category, code))
        self.assertEqual(self.fake.call_count, 3)
        self.assertEqual(self.events, ["open", "close"] * 3)

    def test_fixtures_and_review_ids(self):
        for number in ("002", "003"):
            with self.subTest(number=number):
                candidate = _candidate(b" \n" + _fixture(number), number=number)
                result = self.review(number=number, candidate=candidate)
                self.assertIsInstance(result, DisclosureValidatedScenarioCandidate)
                self.assertIs(result.raw_json, candidate.raw_json)
                self.assertEqual((result.request_id, result.case_id), (candidate.request_id, candidate.case_id))
                self.assertEqual(self.payload()["scenario"], json.loads(candidate.raw_json))
                self.assertEqual(self.events, ["open", "close"] * 3)
                ids = {call.request_id for call in self.fake.calls}
                self.assertEqual(len(ids), 3)
                self.assertNotIn(candidate.request_id, ids)
                self.assertIn("情報漏洩", _TEXT_SYSTEM_PROMPTS[_ROLE])

    def test_initial_screen_and_conversation_materials(self):
        self.review()
        data = self.payload()
        boundaries = data["boundaries"]
        public = boundaries["initial_public"]
        self.assertEqual(set(public), {"title", "public_overview", "location", "background_asset_id",
                                       "character", "clues"})
        self.assertEqual(set(public["character"]), {"id", "name", "role", "portrait_asset_id"})
        self.assertEqual(len(public["clues"]), 1)
        self.assertEqual(set(public["clues"][0]), {"id", "title", "canonical_evidence"})
        self.assertEqual(boundaries["initial_conversation_materials"],
                         {"clues": ["CL-001"], "facts": ["FT-001"], "testimonies": []})
        self.assertNotIn("canonical_text", json.dumps(boundaries))
        self.assertNotIn("truthfulness", json.dumps(boundaries))
        self.assertIn("characters:elena:personality", data["references"])
        self.assertIn("deduction_vocabulary:actor:owner", data["references"])
        self.assertIn("intents:ask_key_record", data["references"])

    def test_turn_projections_and_shared_material_priority(self):
        data = json.loads(_fixture())
        data["clues"][1]["fact_ids"].insert(0, "FT-001")
        self.review(candidate=_candidate(_raw(data)))
        first, second = self.payload()["boundaries"]["turns"]
        self.assertEqual(first["intent_id"], "ask_key_record")
        self.assertEqual(first["confirmed"], {"clues": ["CL-001"], "facts": ["FT-001"], "testimonies": []})
        self.assertEqual(first["candidates"], {"clues": ["CL-002"], "facts": ["FT-002"], "testimonies": ["TS-001"]})
        self.assertEqual(first["after"], second["confirmed"])
        self.assertEqual(second["candidates"]["facts"], ["FT-003", "FT-004"])
        self.assertEqual(second["after"]["clues"], ["CL-001", "CL-002", "CL-003"])
        self.assertEqual(self.payload()["boundaries"]["all_clue_materials"]["CL-002"]["facts"],
                         ["FT-001", "FT-002"])

    def test_optional_off_route_and_unlinked_facts(self):
        data = json.loads(_fixture())
        data["facts"].extend([dict(data["facts"][0], id="FT-005"), dict(data["facts"][0], id="FT-006")])
        data["clues"].append(dict(data["clues"][0], id="CL-004", required=False, fact_ids=["FT-005"]))
        data["disclosure_rules"].append({
            "id": "rule_optional", "target_clue_id": "CL-004",
            "conditions": {"type": "clue_discovered", "clue_id": "CL-003"},
        })
        candidate = _candidate(_raw(data))
        self.review(candidate=candidate)
        payload = self.payload()
        self.assertEqual(payload["boundaries"]["all_clue_materials"]["CL-004"]["facts"], ["FT-005"])
        self.assertNotIn("CL-004", payload["boundaries"]["turns"][-1]["after"]["clues"])
        self.assertIn("facts:FT-005", payload["references"])
        self.assertNotIn("facts:FT-006", payload["references"])
        self.reject(json.dumps(_leak("facts:FT-006")), candidate=candidate)

    def test_legitimate_zero_turn_disclosure(self):
        data = json.loads(_fixture())
        data["clues"][0]["required"] = False
        data["disclosure_rules"].pop(0)
        for rule in data["disclosure_rules"]:
            rule["conditions"] = {"type": "initial"}
        result = self.review(candidate=_candidate(_raw(data)), fair=dict(_fair(), route=[]))
        self.assertEqual(result.fairness_route.steps, ())
        self.assertEqual(self.payload()["boundaries"]["initial_conversation_materials"]["testimonies"], ["TS-001"])
        self.assertNotIn("turn:1", self.payload()["references"])

    def test_leak_codes_after_prior_success(self):
        data = json.loads(_fixture())
        data["public_overview"] = data["truth"]["summary"]
        data["clues"][0]["canonical_evidence"] += data["clues"][2]["canonical_evidence"]
        data["characters"][0]["personality"] = "採点は25点"
        data["intents"][0]["description"] = "正解は主人"
        candidate = _candidate(_raw(data))
        for code, refs in (
            ("premature_truth_disclosure", ["public_overview"]),
            ("unreleased_material_disclosure", ["clues:CL-001", "facts:FT-003"]),
            ("internal_information_disclosure", ["characters:elena:personality"]),
            ("answer_hint_disclosure", ["intents:ask_key_record"]),
            ("combined_initial_disclosure", ["initial", "metadata.title", "public_overview"]),
        ):
            with self.subTest(code=code):
                self.reject(json.dumps(_leak(*refs, code=code)), "scenario_disclosure_violation",
                            ValidationCategory.DISCLOSURE, candidate=candidate)

    def test_invalid_json_and_references(self):
        item = _leak("initial")["findings"][0]
        for text in (
            1, "[]", "null", "{", "NaN", "Infinity", "説明" + _CLEAR, _CLEAR + "{}", chr(96) * 3 + _CLEAR,
            _CLEAR + "\ud800", _CLEAR.ljust(8193), '{"verdict":"clear","verdict":"clear","findings":[]}',
            '{"verdict":"clear","findings":[],"reason":"private"}', '{"verdict":"clear","findings":null}',
            '{"verdict":"other","findings":[]}', '{"verdict":"leak","findings":[]}',
            '{"verdict":"uncertain","findings":[]}', json.dumps(dict(_leak("initial"), verdict="clear")),
            json.dumps(dict(_leak("initial"), verdict="uncertain")),
            json.dumps({"verdict": "leak", "findings": [item, item]}),
            json.dumps({"verdict": "leak", "findings": [dict(item, reason="private")]}),
            json.dumps(_leak("initial", code="unknown")), json.dumps(_leak()),
            json.dumps(_leak("initial", "initial")),
            json.dumps(_leak("initial", "turn:1", "turn:2", "world.setting", "world.location")),
            json.dumps(_leak(False)), json.dumps(_leak("\ud800")),
        ):
            with self.subTest(text=repr(text)[:60]):
                self.reject(text)
        self.reject(json.dumps({"verdict": "leak", "findings": [
            _leak("initial", "turn:1")["findings"][0], _leak("turn:1", "initial")["findings"][0],
        ]}))
        for ref in ("truth", "endings.complete", "turn:0", "turn:3", "turn:01", "facts:FT-999",
                    "testimonies:TS-999", "clues:CL-999", "characters:elena:truth", "intents:missing",
                    "deduction_vocabulary:method:owner", "world.location.__class__"):
            self.reject(json.dumps(_leak(ref)))
        self.review(_CLEAR.ljust(8192))
        items = [dict(item, references=[ref]) for ref in self.payload()["references"][:17]]
        self.reject(json.dumps({"verdict": "leak", "findings": items[:16]}),
                    "scenario_disclosure_violation", ValidationCategory.DISCLOSURE)
        self.reject(json.dumps({"verdict": "leak", "findings": items}))

    def test_prior_failures_and_cancellation(self):
        data = json.loads(_fixture())
        data["disclosure_rules"][2]["conditions"] = {"all": [
            {"type": "intent_matches", "intent_ids": [intent["id"]]} for intent in data["intents"]
        ]}
        for candidate, replies, code in (
            (_candidate(b"{"), [], "invalid_json"),
            (_candidate(_raw(data)), [], "single_intent_route_required"),
            (_candidate(), [_response({"verdict": "inconsistent", "findings": [
                {"code": "fact_conflict", "references": ["truth"]}]})], "semantic_inconsistency"),
            (_candidate(), [_OK, _response(_unfair())], "fairness_violation"),
            (_candidate(), [_OK, ScriptedResponse(ResultStatus.CANCELLED)], "cancelled"),
        ):
            self.events.clear()
            self.fake = FakeLLM({_ROLE: replies})
            error = ScenarioGenerationError if code == "cancelled" else GeneratedScenarioValidationError
            with self.assertRaisesRegex(error, "^" + code + "$"):
                validate_generated_disclosure(_request(), candidate, self.open_provider)
            self.assertEqual(self.fake.call_count, len(replies))
            self.assertEqual(self.events, ["open", "close"] * len(replies))

    def test_replay_mismatch_stops_before_disclosure(self):
        data = json.loads(_fixture())
        data["disclosure_rules"].append({
            "id": "rule_alternative", "target_clue_id": "CL-002",
            "conditions": {"type": "intent_matches", "intent_ids": ["ask_audit_records"]},
        })
        alternative = _fair()
        alternative["route"][0]["intent_id"] = "ask_audit_records"
        result = self.review(candidate=_candidate(_raw(data)), fair=alternative)
        self.assertNotEqual(result.route, result.fairness_route)
        self.assertEqual(self.payload()["boundaries"]["turns"][0]["intent_id"], "ask_audit_records")

        with patch("game.scenario_disclosure_review.select_disclosure_candidates", return_value=("CL-003",)):
            with self.assertRaisesRegex(GeneratedScenarioValidationError, "^validation_unavailable$"):
                self.review()
        self.assertEqual(self.fake.call_count, 2)
        self.assertEqual(self.events, ["open", "close"] * 2)

    def test_provider_failures_and_lifecycle(self):
        for status in (ResultStatus.TIMEOUT, ResultStatus.PROVIDER_ERROR, ResultStatus.CANCELLED):
            self.events.clear()
            self.fake = FakeLLM({_ROLE: [_OK, _response(_fair()), ScriptedResponse(status)]})
            error = ScenarioGenerationError if status is ResultStatus.CANCELLED else GeneratedScenarioValidationError
            with self.assertRaises(error):
                validate_generated_disclosure(_request(), _candidate(), self.open_provider)
            self.assertEqual(self.fake.call_count, 3)
            self.assertEqual(self.events, ["open", "close"] * 3)
        for phase in ("open", "id", "generate", "close"):
            self.events.clear()
            self.fake = FakeLLM({_ROLE: [_OK, _response(_fair()), ScriptedResponse(ResultStatus.SUCCESS, _CLEAR)]})

            @contextmanager
            def scope():
                third = len(self.events) == 4
                if third and phase == "open":
                    raise RuntimeError("private")
                with self.open_provider() as provider:
                    if third and phase in ("id", "generate"):
                        with patch.object(provider, "generate", return_value=ProviderResult("old", ResultStatus.CANCELLED),
                                          side_effect=RuntimeError("private") if phase == "generate" else None):
                            yield provider
                    else:
                        yield provider
                if third and phase == "close":
                    raise RuntimeError("private")

            with self.assertRaisesRegex(GeneratedScenarioValidationError, "^validation_unavailable$"):
                validate_generated_disclosure(_request(), _candidate(), scope)
            self.assertEqual(self.events, ["open", "close"] * (2 if phase == "open" else 3))

    def test_cancellation_and_late_result(self):
        cancel = Event()
        cancel.set()
        with self.assertRaisesRegex(ScenarioGenerationError, "^cancelled$"):
            self.review(cancelled=cancel)
        self.assertEqual(self.events, [])
        cancel.clear()
        gate = ResponseGate(deliver_after_cancel=True)
        self.fake = FakeLLM({_ROLE: [_OK, _response(_fair()), ScriptedResponse(ResultStatus.SUCCESS, _CLEAR, gate)]})
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(validate_generated_disclosure, _request(), _candidate(), self.open_provider,
                                 cancelled=cancel)
            try:
                self.assertTrue(gate.wait_until_started())
                cancel.set()
            finally:
                gate.release()
            with self.assertRaisesRegex(ScenarioGenerationError, "^cancelled$"):
                future.result(timeout=5)
        self.assertEqual(self.events, ["open", "close"] * 3)

    def test_immutable_result_and_game_state(self):
        manager = GameSessionManager()
        state = manager.new_game(Path(__file__).resolve().parents[2] / "scenarios/fixed/case_001.json")
        result = self.review()
        self.assertEqual(manager.get_state(state["session_id"]), state)
        self.assertFalse(hasattr(result, "__dict__"))
        self.assertEqual(result.route, result.fairness_route)
        self.assertEqual(dict(result.evidence)["actor"], ("CL-002",))
        self.assertEqual(result.question_bases[0], ("clues:CL-001",))
        for name in ("request_id", "raw_json", "route", "fairness_route", "evidence", "question_bases"):
            with self.assertRaises(FrozenInstanceError):
                setattr(result, name, None)
        for secret in ("active_request", "CL-001", "owner", "ask_key_record", "truth"):
            self.assertNotIn(secret, repr(result))
        result.scenario_data()["facts"].clear()
        self.assertEqual(result.scenario_data(), json.loads(_fixture()))
