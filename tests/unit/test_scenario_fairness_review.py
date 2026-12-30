"""Offline checks for VM-6f, using scripted reviews and real clue operations."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import FrozenInstanceError, replace
import json
from pathlib import Path
from threading import Event
import unittest
from unittest.mock import patch

from bridge.framework_runtime import _TEXT_SYSTEM_PROMPTS
from bridge.provider_contract import LLMRole, ProviderResult, ResultStatus
from game.disclosure_rules import select_disclosure_candidates
from game.game_session import GameSessionManager
from game.generated_scenario_validation import GeneratedScenarioValidationError
from game.scenario_fairness_review import FairnessValidatedScenarioCandidate, validate_generated_fairness
from game.scenario_generation import ScenarioGenerationError, ValidationCategory
from tests.fakes.fake_llm import FakeLLM
from tests.fakes.scripted_response import ResponseGate, ScriptedResponse
from tests.unit.test_generated_scenario_validation import _candidate, _fixture, _raw, _request

_ROLE = LLMRole.SCENARIO_REVIEWER
_OK = ScriptedResponse(ResultStatus.SUCCESS, '{"verdict":"consistent","findings":[]}')
_UNAVAILABLE = ValidationCategory.VALIDATION_UNAVAILABLE


def _fair(number="002"):
    if number == "002":
        intents = ("ask_key_record", "ask_audit_records")
        answers = ("owner", "main_key", "conceal_secret", "locked_box")
        clues = ([2], [2], [3], [3])
    else:
        intents = ("ask_duty_roster", "ask_equipment_video", "ask_service_order")
        answers = ("butler", "cleaning_entry", "repair", "toolbox")
        clues = ([3], [2, 3], [4], [3])
    return {
        "verdict": "fair", "findings": [],
        "route": [{"intent_id": intent, "basis": [f"clues:CL-{i:03d}"]} for i, intent in enumerate(intents, 1)],
        "deductions": {
            key: {"answer_id": answer, "clue_ids": [f"CL-{i:03d}" for i in ids]}
            for key, answer, ids in zip(("actor", "method", "motive", "location"), answers, clues)
        },
    }


def _unfair(code="reasonable_alternative", target="actor"):
    return {"verdict": "unfair", "route": [], "deductions": {}, "findings": [{"code": code, "target": target}]}


class FairnessReviewTests(unittest.TestCase):
    def setUp(self):
        self.events = []

    @contextmanager
    def open_provider(self):
        self.events.append("open")
        try:
            yield self.fake
        finally:
            self.events.append("close")

    def review(self, response, number="002", candidate=None, cancelled=None):
        self.events.clear()
        self.fake = FakeLLM({_ROLE: [_OK, ScriptedResponse(ResultStatus.SUCCESS, json.dumps(response))]})
        return validate_generated_fairness(
            _request(number), candidate or _candidate(number=number), self.open_provider, cancelled=cancelled,
        )

    def reject(self, response, code="validation_unavailable", category=_UNAVAILABLE, **kwargs):
        with self.assertRaises(GeneratedScenarioValidationError) as caught:
            self.review(response, **kwargs)
        error = caught.exception
        self.assertEqual((error.code, error.category, str(error)), (code, category, code))
        self.assertEqual(self.fake.call_count, 2)
        self.assertEqual(self.events, ["open", "close"] * 2)

    def test_fixtures_and_replayed_clues(self):
        for number, expected in (("002", (("CL-002",), ("CL-003",))),
                                 ("003", (("CL-002",), ("CL-003",), ("CL-004",)))):
            with self.subTest(number=number):
                candidate = _candidate(b" \n" + _fixture(number), number=number)
                result = self.review(_fair(number), number, candidate)
                self.assertIsInstance(result, FairnessValidatedScenarioCandidate)
                self.assertIs(result.raw_json, candidate.raw_json)
                self.assertEqual(result.route, result.fairness_route)
                self.assertEqual(result.route.initial_clue_ids, ("CL-001",))
                self.assertEqual(tuple(step.clue_ids for step in result.fairness_route.steps), expected)
                self.assertEqual(result.scenario_data()["testimonies"][0]["truthfulness"], "false")
                self.assertEqual(dict(result.evidence)["method"], ("CL-002",) if number == "002" else ("CL-002", "CL-003"))
                first, second = self.fake.calls
                self.assertEqual(len({first.request_id, second.request_id, candidate.request_id}), 3)
                self.assertEqual(self.events, ["open", "close"] * 2)
                payload = json.loads(second.prompt)
                self.assertEqual(payload["scenario"], json.loads(candidate.raw_json))
                self.assertEqual(payload["reachability"]["initial_clue_ids"], ["CL-001"])
                self.assertEqual(set(payload["public"]), {
                    "metadata.title", "public_overview", "world.location",
                    "interactive_character.name", "interactive_character.role",
                })
                self.assertNotIn(candidate.request_id, second.prompt)
                self.assertIn("公平性", _TEXT_SYSTEM_PROMPTS[_ROLE])

    def test_answer_and_evidence_for_each_field(self):
        for key in _fair()["deductions"]:
            for change in ({"answer_id": "unknown"}, {"clue_ids": []}, {"clue_ids": ["CL-001"]},
                           {"clue_ids": ["CL-999"]}, {"clue_ids": ["CL-002"] * 2}, {"clue_ids": ["CL-002"] * 6}):
                with self.subTest(key=key, change=change):
                    response = _fair()
                    response["deductions"][key].update(change)
                    self.reject(response)
        response = _fair()
        response["deductions"]["actor"]["answer_id"] = "butler"
        self.reject(response)
        response = _fair()
        response["deductions"]["method"]["clue_ids"] = ["CL-003"]
        self.reject(response)

    def test_optional_clue_cannot_support_deduction(self):
        data = json.loads(_fixture())
        data["clues"][0]["required"] = False
        response = _fair()
        candidate = _candidate(_raw(data))
        self.review(response, candidate=candidate)
        response["deductions"]["actor"]["clue_ids"] = ["CL-001"]
        self.reject(response, candidate=candidate)

    def test_unfair_and_uncertain(self):
        for code, target in (
            ("insufficient_evidence", "location"), ("reasonable_alternative", "actor"),
            ("unnatural_question", "intent:ask_key_record"), ("unsupported_dependency", "scenario"),
            ("biased_vocabulary", "method"),
        ):
            self.reject(_unfair(code, target), "fairness_violation", ValidationCategory.FAIRNESS)
        self.reject(dict(_unfair(), verdict="uncertain", findings=[]))

    def test_turn_start_basis_and_progress(self):
        for basis in (["clues:CL-002"], ["clues:CL-003"], ["truth"], ["facts:FT-001"], ["owner"],
                      ["intents"], ["clues:CL-999"], [], ["world.location"] * 2,
                      ["metadata.title", "public_overview", "world.location", "interactive_character.name",
                       "interactive_character.role"]):
            response = _fair()
            response["route"][0]["basis"] = basis
            self.reject(response)
        for intent in ("unknown", "ask_audit_records", ["ask_key_record"]):
            response = _fair()
            response["route"][0]["intent_id"] = intent
            self.reject(response)
        response = _fair()
        response["route"].pop()
        self.reject(response)
        response = _fair()
        response["route"].append(response["route"][0])
        self.reject(response)

    def test_alternative_and_repeated_intent(self):
        data = json.loads(_fixture())
        rules = data["disclosure_rules"]
        rules.append({"id": "rule_extra", "target_clue_id": "CL-002",
                      "conditions": {"type": "intent_matches", "intent_ids": ["ask_audit_records"]}})
        response = _fair()
        response["route"][0] = {"intent_id": "ask_audit_records", "basis": ["metadata.title", "public_overview"]}
        result = self.review(response, candidate=_candidate(_raw(data)))
        self.assertNotEqual(result.route, result.fairness_route)
        self.assertEqual(result.route.steps[0].intent_ids, ("ask_key_record",))
        self.assertEqual([step.intent_ids for step in result.fairness_route.steps], [("ask_audit_records",)] * 2)
        self.assertEqual(result.question_bases[1], ("clues:CL-002",))

    def test_zero_turns(self):
        data = json.loads(_fixture())
        data["clues"][0]["required"] = False
        data["disclosure_rules"].pop(0)
        for rule in data["disclosure_rules"]:
            rule["conditions"] = {"type": "initial"}
        result = self.review(dict(_fair(), route=[]), candidate=_candidate(_raw(data)))
        self.assertEqual(result.fairness_route.initial_clue_ids, ("CL-002", "CL-003"))
        self.assertEqual(result.fairness_route.steps, ())
        self.reject(dict(_fair(), route=[]))

    def test_strict_response(self):
        item = _unfair()["findings"][0]
        for response in (
            [], None, dict(_fair(), verdict="unknown"), dict(_fair(), extra="private"),
            dict(_fair(), route=None), dict(_fair(), route=_fair()["route"] * 3),
            dict(_fair(), route=[dict(_fair()["route"][0], question="text")]),
            dict(_fair(), deductions={}), dict(_fair(), deductions=dict(_fair()["deductions"], extra={})),
            dict(_fair(), findings=[item]), dict(_unfair(), route=[{}]), dict(_unfair(), deductions={"actor": {}}),
            dict(_unfair(), findings=[]), dict(_unfair(), findings=[item, item]), _unfair("unknown"),
            _unfair(target="intent:missing"), _unfair(target="truth"), dict(_unfair(), verdict="uncertain"),
            dict(_unfair(), findings=[dict(item, reason="private")]),
        ):
            self.reject(response)
        findings = [{"code": code, "target": target}
                    for code in ("insufficient_evidence", "reasonable_alternative", "biased_vocabulary")
                    for target in ("actor", "method", "motive", "location", "scenario", "intent:ask_key_record")]
        self.reject(dict(_unfair(), findings=findings[:16]), "fairness_violation", ValidationCategory.FAIRNESS)
        self.reject(dict(_unfair(), findings=findings[:17]))
        for text in ("{", "NaN", "Infinity", "説明{}", "{}\n{}", chr(96) * 3 + "{}",
                     '{"verdict":"unfair","verdict":"unfair","route":[],"deductions":{},"findings":[]}',
                     json.dumps(_fair()) + "\ud800", json.dumps(_fair()).ljust(8193)):
            self.fake = FakeLLM({_ROLE: [_OK, ScriptedResponse(ResultStatus.SUCCESS, text)]})
            with self.assertRaisesRegex(GeneratedScenarioValidationError, "^validation_unavailable$"):
                validate_generated_fairness(_request(), _candidate(), self.open_provider)
        self.fake = FakeLLM({_ROLE: [_OK, ScriptedResponse(ResultStatus.SUCCESS, json.dumps(_fair()).ljust(8192))]})
        validate_generated_fairness(_request(), _candidate(), self.open_provider)

    def test_prior_stage_stops_pipeline(self):
        data = json.loads(_fixture())
        data["disclosure_rules"][2]["conditions"] = {"all": [
            {"type": "intent_matches", "intent_ids": [intent["id"]]} for intent in data["intents"]
        ]}
        for candidate, first, code, calls in (
            (_candidate(_raw(data)), _OK, "single_intent_route_required", 0),
            (_candidate(), ScriptedResponse(ResultStatus.CANCELLED), "cancelled", 1),
            (_candidate(b"{"), _OK, "invalid_json", 0),
            (_candidate(), ScriptedResponse(ResultStatus.SUCCESS, '{"verdict":"uncertain","findings":[]}'),
             "validation_unavailable", 1),
            (_candidate(), ScriptedResponse(ResultStatus.SUCCESS, '{"verdict":"inconsistent","findings":'
                                          '[{"code":"fact_conflict","references":["truth"]}]}'),
             "semantic_inconsistency", 1),
        ):
            self.fake = FakeLLM({_ROLE: [first]})
            self.events.clear()
            error = ScenarioGenerationError if code == "cancelled" else GeneratedScenarioValidationError
            with self.assertRaisesRegex(error, "^" + code + "$"):
                validate_generated_fairness(_request(), candidate, self.open_provider)
            self.assertEqual(self.fake.call_count, calls)
            self.assertEqual(self.events, ["open", "close"] * calls)

    def test_provider_failures_and_close(self):
        for status in (ResultStatus.PROVIDER_ERROR, ResultStatus.TIMEOUT, ResultStatus.CANCELLED):
            self.events.clear()
            self.fake = FakeLLM({_ROLE: [_OK, ScriptedResponse(status)]})
            error = ScenarioGenerationError if status is ResultStatus.CANCELLED else GeneratedScenarioValidationError
            with self.assertRaises(error):
                validate_generated_fairness(_request(), _candidate(), self.open_provider)
            self.assertEqual(self.fake.call_count, 2)
            self.assertEqual(self.events, ["open", "close"] * 2)
        for phase in ("id", "open", "close", "generate"):
            self.events.clear()
            self.fake = FakeLLM({_ROLE: [_OK, ScriptedResponse(ResultStatus.SUCCESS, json.dumps(_fair()))]})

            @contextmanager
            def scope():
                second = bool(self.events)
                if second and phase == "open":
                    raise RuntimeError("private")
                with self.open_provider() as provider:
                    if second and phase in ("id", "generate"):
                        with patch.object(provider, "generate", side_effect=RuntimeError("private") if phase == "generate" else None,
                                          return_value=ProviderResult("old", ResultStatus.CANCELLED)):
                            yield provider
                    else:
                        yield provider
                if second and phase == "close":
                    raise RuntimeError("private")

            with self.assertRaisesRegex(GeneratedScenarioValidationError, "^validation_unavailable$"):
                validate_generated_fairness(_request(), _candidate(), scope)
            self.assertEqual(self.events, ["open", "close"] * (1 if phase == "open" else 2))

    def test_cancellation_and_late_delivery(self):
        cancel = Event()
        cancel.set()
        with self.assertRaisesRegex(ScenarioGenerationError, "^cancelled$"):
            self.review(_fair(), cancelled=cancel)
        self.assertEqual(self.events, [])
        cancel.clear()
        gate = ResponseGate(deliver_after_cancel=True)
        self.fake = FakeLLM({_ROLE: [_OK, ScriptedResponse(ResultStatus.SUCCESS, json.dumps(_fair()), gate)]})
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(validate_generated_fairness, _request(), _candidate(), self.open_provider,
                                 cancelled=cancel)
            try:
                self.assertTrue(gate.wait_until_started())
                cancel.set()
            finally:
                gate.release()
            with self.assertRaisesRegex(ScenarioGenerationError, "^cancelled$"):
                future.result(timeout=5)
        self.assertEqual(self.events, ["open", "close"] * 2)

        cancel.clear()

        def cancel_during_replay(*args):
            cancel.set()
            return select_disclosure_candidates(*args)

        with patch("game.scenario_fairness_review.select_disclosure_candidates", side_effect=cancel_during_replay):
            with self.assertRaisesRegex(ScenarioGenerationError, "^cancelled$"):
                self.review(_fair(), cancelled=cancel)
        self.assertEqual(self.events, ["open", "close"] * 2)

    def test_immutable_private_result_and_state(self):
        manager = GameSessionManager()
        state = manager.new_game(Path(__file__).resolve().parents[2] / "scenarios/fixed/case_001.json")
        result = self.review(_fair())
        self.assertEqual(manager.get_state(state["session_id"]), state)
        self.assertFalse(hasattr(result, "__dict__"))
        for name in ("raw_json", "route", "fairness_route", "evidence", "question_bases"):
            with self.assertRaises(FrozenInstanceError):
                setattr(result, name, None)
        for secret in ("active_request", "CL-001", "owner", "ask_key_record"):
            self.assertNotIn(secret, repr(result))
        result.scenario_data()["clues"].clear()
        self.assertEqual(result.scenario_data(), json.loads(_fixture()))
