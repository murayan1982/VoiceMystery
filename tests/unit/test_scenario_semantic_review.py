"""Offline VM-6e checks of the review contract, not model accuracy."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import FrozenInstanceError, replace
import json
from pathlib import Path
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from bridge.framework_runtime import FrameworkRuntime
from bridge.provider_contract import LLMRole, ProviderResult, ResultStatus
from bridge.text_conversation import FrameworkTextProvider
from game.game_session import GameSessionManager
from game.generated_scenario_validation import GeneratedScenarioValidationError, validate_generated_reachability
from game.scenario_generation import ScenarioGenerationError, ValidationCategory
from game.scenario_semantic_review import SemanticValidatedScenarioCandidate, validate_generated_semantics
from tests.fakes.fake_llm import FakeLLM
from tests.fakes.scripted_response import ResponseGate, ScriptedResponse
from tests.unit.test_generated_scenario_validation import _candidate, _fixture, _raw, _request

_ROLE = LLMRole.SCENARIO_REVIEWER
_OK = '{"verdict":"consistent","findings":[]}'
_UNAVAILABLE = ValidationCategory.VALIDATION_UNAVAILABLE


def _finding(*refs, code="fact_conflict"):
    return {"code": code, "references": list(refs)}


def _bad(*findings):
    return json.dumps({"verdict": "inconsistent", "findings": findings})


class SemanticReviewTests(unittest.TestCase):
    def setUp(self):
        self.lifecycle = []
        self.fake()

    def fake(self, text=_OK, status=ResultStatus.SUCCESS, gate=None):
        self.provider = FakeLLM({_ROLE: [ScriptedResponse(status, text, gate)]})

    @contextmanager
    def open_provider(self):
        self.lifecycle.append("open")
        try:
            yield self.provider
        finally:
            self.lifecycle.append("close")

    def review(self, number="002", candidate=None, **kwargs):
        return validate_generated_semantics(
            _request(number), candidate or _candidate(number=number), self.open_provider, **kwargs,
        )

    def reject(self, code="validation_unavailable", category=_UNAVAILABLE, **kwargs):
        with self.assertRaises(GeneratedScenarioValidationError) as caught:
            self.review(**kwargs)
        error = caught.exception
        self.assertEqual((error.code, error.category, str(error)), (code, category, code))
        if code != "semantic_inconsistency":
            self.assertIsNone(error.semantic_diagnostic)
        return error

    def test_fixtures_and_distinct_ids(self):
        ids = set()
        for number in ("002", "003"):
            with self.subTest(number=number):
                self.fake()
                candidate = _candidate(b" \n" + _fixture(number), number=number)
                expected = validate_generated_reachability(_request(number), candidate)
                result = self.review(number, candidate)
                self.assertIsInstance(result, SemanticValidatedScenarioCandidate)
                self.assertIs(result.raw_json, candidate.raw_json)
                self.assertEqual((result.request_id, result.case_id, result.route),
                                 (expected.request_id, expected.case_id, expected.route))
                call, = self.provider.calls
                self.assertEqual(call.role, _ROLE)
                self.assertNotEqual(call.request_id, candidate.request_id)
                ids.add(call.request_id)
                self.assertEqual(json.loads(call.prompt)["scenario"], json.loads(candidate.raw_json))
                self.assertNotIn(candidate.request_id, call.prompt)
        self.assertEqual(len(ids), 2)
        self.assertEqual(self.lifecycle, ["open", "close"] * 2)

    def test_false_and_mixed_testimony(self):
        data = json.loads(_fixture())
        testimony = data["testimonies"][0]
        self.assertEqual(testimony["truthfulness"], "false")
        self.assertEqual(self.review().scenario_data(), data)
        testimony.update(truthfulness="mixed", canonical_text="16:05に入室したが手紙には触れていない。")
        self.fake()
        self.assertEqual(self.review(candidate=_candidate(_raw(data))).scenario_data(), data)

    def test_conflicting_candidates_and_codes(self):
        data = json.loads(_fixture())
        data["facts"][0]["canonical_text"] = "16:00に紛失が発覚し、16:15に持ち出した。"
        data["public_overview"] = "事件は庭で起きた。"
        candidate = _candidate(_raw(data))
        validate_generated_reachability(_request(), candidate)
        for code, refs in (
            ("truth_fact_conflict", ("truth", "facts:FT-001")),
            ("fact_conflict", ("facts:FT-001", "facts:FT-002")),
            ("timeline_conflict", ("facts:FT-001",)),
            ("testimony_truthfulness_conflict", ("testimonies:TS-001", "facts:FT-002")),
            ("clue_conflict", ("clues:CL-001", "facts:FT-001")),
            ("narrative_conflict", ("world", "public_overview")),
        ):
            with self.subTest(code=code):
                self.fake(_bad(_finding(*refs, code=code)))
                error = self.reject("semantic_inconsistency", ValidationCategory.SEMANTIC_CONSISTENCY,
                                    candidate=candidate)
                diagnostic = error.semantic_diagnostic
                self.assertEqual((diagnostic["total"], diagnostic["counts"][code]), (1, 1))
                self.assertEqual(len(diagnostic["counts"]), 6)
                self.assertEqual(sum(diagnostic["counts"].values()), 1)
                with self.assertRaises(TypeError):
                    diagnostic["counts"][code] = 0
                with self.assertRaises(TypeError):
                    diagnostic["total"] = 0
                self.assertEqual(self.provider.call_count, 1)
                self.assertEqual(self.lifecycle, ["open", "close"])
                self.lifecycle.clear()

    def test_invalid_outputs(self):
        item = _finding("truth")
        for text in (
            1, [], "[]", "null", "{", chr(96) * 3 + _OK, "説明" + _OK, _OK + "end",
            _OK.ljust(8193), _OK + "\ud800",
            '{"verdict":"consistent","verdict":"consistent","findings":[]}',
            '{"verdict":"inconsistent","findings":[{"code":"fact_conflict","code":"fact_conflict","references":["truth"]}]}',
            '{"verdict":"consistent","findings":[],"reason":"private"}',
            '{"verdict":"consistent","findings":null}', '{"verdict":"other","findings":[]}',
            '{"verdict":true,"findings":[]}', '{"verdict":"uncertain","findings":[]}',
            '{"verdict":"consistent","findings":[NaN]}', '{"verdict":"consistent","findings":[Infinity]}',
            _bad(), _bad(item, item), _bad(None), _bad(dict(item, reason="private")),
            _bad(_finding("truth", code="unknown")), _bad(_finding()), _bad(_finding("truth", "truth")),
            _bad(_finding("truth", "world", "metadata", "public_overview", "clues:CL-001")),
            _bad(_finding("facts:FT-999")), _bad(_finding("truth.actor_id")), _bad(_finding("\ud800")),
            _bad(dict(item, references="truth")), _bad(_finding(False)),
            _bad(_finding("truth", "world"), _finding("world", "truth")),
            _bad(item).replace("inconsistent", "consistent"), _bad(item).replace("inconsistent", "uncertain"),
        ):
            with self.subTest(text=repr(text)[:60]):
                self.fake(text)
                self.reject()
                self.assertEqual(self.provider.call_count, 1)
                self.assertEqual(self.lifecycle, ["open", "close"])
                self.lifecycle.clear()

    def test_valid_bounds_and_references(self):
        self.fake(_OK.ljust(8192))
        self.review()
        refs = json.loads(self.provider.calls[0].prompt)["references"]
        self.assertIn("characters:elena", refs)
        self.assertIn("endings.unresolved", refs)
        self.assertIn("deduction_vocabulary.location", refs)
        findings = [_finding(ref) for ref in refs[:15]] + [_finding(*refs[:4])]
        self.fake(_bad(*findings))
        error = self.reject("semantic_inconsistency", ValidationCategory.SEMANTIC_CONSISTENCY)
        self.assertEqual(error.semantic_diagnostic["total"], 16)
        self.assertEqual(error.semantic_diagnostic["counts"]["fact_conflict"], 16)
        self.fake(_bad(*findings, _finding(refs[15])))
        self.reject()

    def test_provider_status_and_id(self):
        for status in (ResultStatus.TIMEOUT, ResultStatus.PROVIDER_ERROR, ResultStatus.CANCELLED):
            with self.subTest(status=status):
                self.fake(None, status)
                if status is ResultStatus.CANCELLED:
                    with self.assertRaisesRegex(ScenarioGenerationError, "^cancelled$"):
                        self.review()
                else:
                    self.reject()
                self.assertEqual(self.lifecycle, ["open", "close"])
                self.lifecycle.clear()
        for result in (None, ProviderResult("old", ResultStatus.SUCCESS, _OK),
                       ProviderResult("old", ResultStatus.CANCELLED)):
            self.provider = Mock()
            self.provider.generate.return_value = result
            self.reject()

    def test_prior_failures_do_not_open_provider(self):
        data = json.loads(_fixture())
        data["disclosure_rules"][2]["conditions"] = {"all": [
            {"type": "intent_matches", "intent_ids": [intent["id"]]} for intent in data["intents"]
        ]}
        for candidate in (_candidate(b"{"), replace(_candidate(), request_id="other"), _candidate(_raw(data))):
            with self.assertRaises(GeneratedScenarioValidationError) as prior:
                validate_generated_reachability(_request(), candidate)
            self.reject(prior.exception.code, prior.exception.category, candidate=candidate)
        self.assertEqual(self.lifecycle, [])
        self.assertEqual(self.provider.call_count, 0)

    def test_context_errors_and_no_retry(self):
        for phase in ("open", "generate", "close"):
            with self.subTest(phase=phase):
                self.provider = Mock()
                self.provider.generate.side_effect = RuntimeError("private") if phase == "generate" else (
                    lambda req: ProviderResult(req.request_id, ResultStatus.SUCCESS, _OK)
                )

                @contextmanager
                def scope():
                    if phase == "open":
                        raise RuntimeError("private")
                    with self.open_provider() as provider:
                        yield provider
                    if phase == "close":
                        raise RuntimeError("private")

                with self.assertRaisesRegex(GeneratedScenarioValidationError, "^validation_unavailable$") as caught:
                    validate_generated_semantics(_request(), _candidate(), scope)
                self.assertTrue(caught.exception.__suppress_context__)
                self.assertEqual(self.provider.generate.call_count, int(phase != "open"))
                self.assertEqual(self.lifecycle, [] if phase == "open" else ["open", "close"])
                self.lifecycle.clear()

    def test_cancel_before_and_during_review(self):
        cancelled = Event()
        cancelled.set()
        with self.assertRaisesRegex(ScenarioGenerationError, "^cancelled$"):
            self.review(cancelled=cancelled)
        self.assertEqual(self.lifecycle, [])
        cancelled.clear()
        gate = ResponseGate(deliver_after_cancel=True)
        self.fake(gate=gate)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.review, cancelled=cancelled)
            try:
                self.assertTrue(gate.wait_until_started())
                cancelled.set()
            finally:
                gate.release()
            with self.assertRaisesRegex(ScenarioGenerationError, "^cancelled$"):
                future.result(timeout=5)
        self.assertEqual(self.lifecycle, ["open", "close"])
        self.assertEqual(self.provider.call_count, 1)

    def test_immutable_result_and_unchanged_game(self):
        manager = GameSessionManager()
        state = manager.new_game(Path(__file__).resolve().parents[2] / "scenarios/fixed/case_001.json")
        result = self.review()
        self.assertEqual(manager.get_state(state["session_id"]), state)
        self.assertFalse(hasattr(result, "__dict__"))
        for key in ("request_id", "raw_json", "route"):
            with self.assertRaises(FrozenInstanceError):
                setattr(result, key, None)
        for secret in ("active_request", "CL-001", "ask_key_record", "truth"):
            self.assertNotIn(secret, repr(result))
        result.scenario_data()["facts"].clear()
        self.assertEqual(result.scenario_data(), json.loads(_fixture()))

    def test_framework_public_session_uses_reviewer_prompt(self):
        config = SimpleNamespace(allow_real_api=True, framework_provider="openai", model="fixture",
                                 get_secret=lambda key: "fixture")
        fw = Mock()
        session = Mock()
        session.ask_result.return_value = SimpleNamespace(is_completed=True, text=_OK)
        prompts = []

        def create(**kwargs):
            self.assertEqual(set(kwargs), {"preset", "provider", "model", "project_root"})
            prompts.append((kwargs["project_root"] / "characters/voice_mystery/system.txt").read_text("utf8"))
            return session

        fw.create_text_chat_session.side_effect = create
        self.provider = FrameworkTextProvider(config=config)
        with patch.dict("os.environ", {"VOICEMYSTERY_ALLOW_REAL_API": "1"}), \
                patch("bridge.framework_runtime.sys", SimpleNamespace(
                    flags=SimpleNamespace(isolated=True), dont_write_bytecode=True,
                )), patch.object(FrameworkRuntime, "_load_framework", return_value=fw), \
                patch.object(FrameworkRuntime, "verify_loaded_origins"):
            self.review()
        fw.create_text_chat_session.assert_called_once()
        session.ask_result.assert_called_once()
        session.close.assert_called_once()
        for word in ("物語整合性", "命令", "生成・修正", "JSON"):
            self.assertIn(word, prompts[0])
