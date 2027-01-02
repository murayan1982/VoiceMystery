"""VM-6h offline integration checks with the existing scripted generator and reviewers."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import FrozenInstanceError
from io import BytesIO
import json
from pathlib import Path
from threading import Event
import unittest
from unittest.mock import patch

from bridge.provider_contract import LLMRequest, LLMRole, ProviderResult, ResultStatus
from game import scenario_generation_pipeline as pipeline
from game.game_session import GameSessionManager
from game.scenario_generation import ScenarioGenerationError, ScenarioGenerationRequest, ValidationCategory
from game.scenario_generation_pipeline import FallbackOutcome, GeneratedOutcome, run_scenario_generation
from tests.fakes.fake_llm import FakeLLM
from tests.fakes.scripted_response import ResponseGate, ScriptedResponse
from tests.unit.test_generated_scenario_validation import _fixture, _raw, _request
from tests.unit.test_scenario_disclosure_review import _CLEAR, _leak, _response
from tests.unit.test_scenario_fairness_review import _OK, _fair, _unfair

_GENERATE = LLMRole.SCENARIO_GENERATOR
_REVIEW = LLMRole.SCENARIO_REVIEWER
_FIXED = Path(__file__).resolve().parents[2] / "scenarios/fixed/case_001.json"
_STRUCTURE = ValidationCategory.STRUCTURE
_UNAVAILABLE = ValidationCategory.VALIDATION_UNAVAILABLE


def _success(text):
    return ScriptedResponse(ResultStatus.SUCCESS, text)


def _reviews(number="002"):
    return [_OK, _response(_fair(number)), _success(_CLEAR)]


class GenerationPipelineTests(unittest.TestCase):
    def script(self, generated, reviews=()):
        self.fake = FakeLLM({_GENERATE: generated, _REVIEW: reviews})
        self.events = []

    @contextmanager
    def open_provider(self):
        self.events.append("open")
        try:
            yield self.fake
        finally:
            self.events.append("close")

    def run_pipeline(self, request=None, cancelled=None):
        return run_scenario_generation(request if request is not None else _request(), self.open_provider, cancelled=cancelled)

    def assert_counts(self, result, attempts, generated, reviews):
        self.assertEqual((result.attempts, result.generation_calls, result.reviewer_calls, result.total_calls),
                         (attempts, generated, reviews, generated + reviews))
        self.assertEqual(self.fake.call_count, result.total_calls)
        self.assertEqual(self.events, ["open", "close"] * result.total_calls)

    def test_first_success(self):
        for number in ("002", "003"):
            with self.subTest(number=number):
                raw = b" \n" + _fixture(number)
                self.script([_success(raw.decode())], _reviews(number))
                result = self.run_pipeline(_request(number))
                self.assertIsInstance(result, GeneratedOutcome)
                self.assertEqual(result.kind, "generated")
                self.assert_counts(result, 1, 1, 3)
                self.assertEqual(result.failures, ())
                self.assertEqual(result.candidate.raw_json, raw)
                self.assertEqual(result.candidate.fairness_route, result.candidate.route)
                self.assertEqual(len(result.candidate.evidence), 4)
                self.assertEqual([call.role for call in self.fake.calls], [_GENERATE, _REVIEW, _REVIEW, _REVIEW])
                self.assertEqual([call.case_id for call in self.fake.calls], ["CASE-" + number] * 4)

    def test_diagnostics_preserve_validation_codes(self):
        asset = json.loads(_fixture())
        asset["world"]["background_asset_id"] = "bg_unknown"
        reference = json.loads(_fixture())
        reference["clues"][0]["fact_ids"] = ["FT-999"]
        unreachable = json.loads(_fixture())
        unreachable["disclosure_rules"][2]["conditions"] = {"all": [
            {"type": "intent_matches", "intent_ids": [intent["id"]]} for intent in unreachable["intents"]
        ]}
        self.script([_success("{")] + [_success(_raw(data).decode()) for data in (asset, reference, unreachable)])
        rows = []
        outcome = run_scenario_generation(_request(), self.open_provider, observe=lambda **row: rows.append(row))
        self.assertIsInstance(outcome, FallbackOutcome)
        failed = [row for row in rows if row["result"] == "fail"]
        self.assertEqual([row["trial"] for row in failed], [1, 2, 3, 4])
        self.assertEqual([row["category"] for row in failed], [item.value for item in outcome.failures])
        self.assertEqual([row["code"] for row in failed[:3]], ["invalid_json", "unregistered_asset", "invalid_reference"])
        self.assertEqual(failed[-1]["stage"], "reachability")
        self.assertEqual(failed[-1]["code"], "single_intent_route_required")
        self.assertEqual([row["action"] for row in failed], ["retry", "retry", "retry", "exhausted"])
        self.assertNotIn("FT-999", str(rows))
        self.assertEqual([row.get("reference_diagnostic") for row in failed], [None, None, "clue_fact", None])
        self.assertEqual([row["stage"] for row in rows if row["trial"] == 3],
                         ["generation", "references_assets_constraints"])

    def test_reference_diagnostics_through_pipeline(self):
        from game.scenario_validation import _condition_leaves

        for code, section, field, value in (
            ("actor", "truth", "actor_id", "unknown_person"),
            ("speaker", "testimonies", "speaker_id", "unknown_person"),
            ("contradiction_fact", "testimonies", "contradicts_fact_ids", ["FT-999"]),
            ("clue_fact", "clues", "fact_ids", ["FT-999"]),
            ("clue_testimony", "clues", "testimony_ids", ["TS-999"]),
            ("disclosure_target", "disclosure_rules", "target_clue_id", "CL-999"),
            ("condition_clue", "conditions", "clue_id", "CL-999"),
            ("condition_intent", "conditions", "intent_ids", ["ask_unknown"]),
        ):
            with self.subTest(code=code):
                data = json.loads(_fixture())
                if section == "conditions":
                    target = next(leaf for rule in data["disclosure_rules"]
                                  for leaf in _condition_leaves(rule["conditions"]) if field in leaf)
                elif section == "truth":
                    target = data[section]
                else:
                    target = data[section][0]
                target[field] = value
                self.script([_success(_raw(data).decode()), _success(_fixture().decode())], _reviews())
                rows = []
                result = run_scenario_generation(_request(), self.open_provider, observe=lambda **row: rows.append(row))
                self.assert_counts(result, 2, 2, 3)
                self.assertEqual(rows[1]["reference_diagnostic"], code)
                self.assertEqual(rows[1]["code"], "invalid_reference")
                self.assertEqual(rows[1]["stage"], "references_assets_constraints")
                self.assertNotIn(str(value), str(rows))

    def test_reference_observer_compatibility_and_failure(self):
        data = json.loads(_fixture())
        data["truth"]["actor_id"] = "unknown_person"
        rejected = _success(_raw(data).decode())
        seen = []

        def legacy(*, trial, stage, result, category, code, reviewer, action, json_diagnostic):
            seen.append(stage)

        self.script([rejected, _success(_fixture().decode())], _reviews())
        result = run_scenario_generation(_request(), self.open_provider, observe=legacy)
        self.assert_counts(result, 2, 2, 3)
        self.assertEqual(seen.count("references_assets_constraints"), 2)

        def failing(*, reference_diagnostic=None, **row):
            if reference_diagnostic is not None:
                seen.append(reference_diagnostic)
                raise TypeError("private")

        self.script([rejected])
        with self.assertRaises(ScenarioGenerationError) as raised:
            run_scenario_generation(_request(), self.open_provider, observe=failing)
        self.assertNotIn("private", str(raised.exception))
        self.assertEqual(seen.count("actor"), 1)
        self.assertEqual(self.fake.call_count, 1)

    def test_review_diagnostics_distinguish_verdicts_and_invalid_responses(self):
        for index, stage in enumerate(("semantic", "fairness", "disclosure")):
            uncertain = {"verdict": "uncertain", "findings": []}
            if stage == "fairness":
                uncertain.update(route=[], deductions={})
            invalid = {"verdict": "inconsistent" if stage == "semantic" else "leak", "findings": [
                {"code": "fact_conflict" if stage == "semantic" else "internal_information_disclosure",
                 "references": ["private-identifier"]},
            ]}
            if stage == "fairness":
                invalid = _unfair(target="private-identifier")
            for response, expected in ((_response(uncertain), "uncertain"), (_success("{"), "invalid_json"),
                                       (_success('{"private":"hidden"}'), "invalid_schema"),
                                       (_response(invalid), "invalid_reference")):
                with self.subTest(stage=stage, expected=expected):
                    self.script([_success(_fixture().decode())] * 2, [*_reviews()[:index], response, *_reviews()])
                    rows = []
                    result = run_scenario_generation(_request(), self.open_provider, observe=lambda **row: rows.append(row))
                    self.assertEqual(result.failures, (_UNAVAILABLE,))
                    failure = next(row for row in rows if row["result"] == "fail")
                    self.assertEqual((failure["stage"], failure["reviewer"], failure["code"]),
                                     (stage, expected, "validation_unavailable"))
                    self.assertNotIn("semantic_diagnostic", failure)
                    self.assertNotIn("private", str(rows))
                    self.assertNotIn("hidden", str(rows))

    def test_structural_retry(self):
        self.script([_success("{"), _success(_fixture().decode())], _reviews())
        result = self.run_pipeline()
        self.assert_counts(result, 2, 2, 3)
        self.assertEqual(result.failures, (_STRUCTURE,))
        self.assertEqual(result.trial_request.error_categories, (_STRUCTURE,))
        data = json.loads(_fixture())
        data["disclosure_rules"][2]["conditions"] = {"all": [
            {"type": "intent_matches", "intent_ids": [intent["id"]]} for intent in data["intents"]
        ]}
        self.script([_success(_raw(data).decode()), _success(_fixture().decode())], _reviews())
        result = self.run_pipeline()
        self.assertEqual(result.trial_request.error_categories, (ValidationCategory.REACHABILITY,))

    def test_quality_failures_and_last_category_only(self):
        inconsistent = _response({"verdict": "inconsistent", "findings": [
            {"code": "fact_conflict", "references": ["truth"]},
        ]})
        self.script([_success(_fixture().decode())] * 4,
                    [inconsistent, _OK, _response(_unfair()), _OK, _response(_fair()),
                     _response(_leak("initial")), *_reviews()])
        rows = []
        result = run_scenario_generation(_request(), self.open_provider, observe=lambda **row: rows.append(row))
        failed = [row for row in rows if row["result"] == "fail"]
        self.assertEqual([row["reviewer"] for row in failed], ["rejected"] * 3)
        self.assertEqual(failed[0]["semantic_diagnostic"]["counts"]["fact_conflict"], 1)
        self.assertTrue(all("semantic_diagnostic" not in row for row in failed[1:]))
        self.assertEqual(failed[0]["semantic_diagnostic"]["total"], 1)
        self.assertEqual([row["code"] for row in failed],
                         ["semantic_inconsistency", "fairness_violation", "scenario_disclosure_violation"])
        self.assert_counts(result, 4, 4, 9)
        self.assertEqual(result.failures, (ValidationCategory.SEMANTIC_CONSISTENCY,
                                           ValidationCategory.FAIRNESS, ValidationCategory.DISCLOSURE))
        prompts = [call.prompt for call in self.fake.calls if call.role is _GENERATE]
        for prompt, categories in zip(prompts, [[], *[[item.value] for item in result.failures]]):
            self.assertIn("前回の検証エラー分類 " + json.dumps(categories), prompt)

    def test_legacy_observer_without_semantic_keyword(self):
        rejected = _response({"verdict": "inconsistent", "findings": [
            {"code": "fact_conflict", "references": ["truth"]},
        ]})
        self.script([_success(_fixture().decode())] * 2, [rejected, *_reviews()])
        seen = []

        def observer(*, trial, stage, result, category, code, reviewer, action, json_diagnostic):
            seen.append((stage, code, action))

        result = run_scenario_generation(_request(), self.open_provider, observe=observer)
        self.assertIn(("semantic", "semantic_inconsistency", "retry"), seen)
        self.assert_counts(result, 2, 2, 4)

    def test_failed_generation_responses(self):
        for reply, category in (
            (_success(1), _STRUCTURE), (_success(" " * 131073), _STRUCTURE),
            (_success("  "), _STRUCTURE), (_success("\ud800"), _STRUCTURE),
            (ScriptedResponse(ResultStatus.PROVIDER_ERROR), _UNAVAILABLE),
            (ScriptedResponse(ResultStatus.TIMEOUT), _UNAVAILABLE),
        ):
            with self.subTest(category=category):
                self.script([reply, _success(_fixture().decode())], _reviews())
                result = self.run_pipeline()
                self.assert_counts(result, 2, 2, 3)
                self.assertEqual(result.failures, (category,))
        self.script([_success(_fixture().decode())] * 4, [_success('{"verdict":"uncertain","findings":[]}')] * 4)
        self.assertEqual(self.run_pipeline().failures, (_UNAVAILABLE,) * 4)
        self.script([_success(_fixture().decode())], _reviews())
        with patch.object(self.fake, "generate", side_effect=[
            ProviderResult("old", ResultStatus.SUCCESS, "private"), RuntimeError("private"),
            *[ProviderResult("old", ResultStatus.TIMEOUT)] * 2,
        ]) as generate:
            result = self.run_pipeline()
        self.assertEqual(generate.call_count, 4)
        self.assertEqual((result.generation_calls, result.reviewer_calls), (4, 0))
        self.assertEqual(result.failures, (_UNAVAILABLE,) * 4)

    def test_exhaustion_and_notification(self):
        self.script([_success("{")] * 5)
        result = self.run_pipeline()
        self.assertIsInstance(result, FallbackOutcome)
        self.assert_counts(result, 4, 4, 0)
        self.assertEqual(result.failures, (_STRUCTURE,) * 4)
        self.assertEqual((result.kind, result.case_id), ("fallback", "CASE-001"))
        self.assertEqual(result.raw_json, _FIXED.read_bytes())
        self.assertEqual(result.route.initial_clue_ids, ("CL-001",))
        self.assertEqual(result.notification_code, "scenario_generation_fallback")
        self.assertEqual(result.notification_text, "シナリオの生成に失敗したため、固定事件に切り替えます。")

    def test_sixteen_calls_and_fourth_success(self):
        leak = [*_reviews()[:2], _response(_leak("public_overview"))]
        for final, kind in ((leak, "fallback"), (_reviews(), "generated")):
            with self.subTest(kind=kind):
                self.script([_success(_fixture().decode())] * 5, leak * 3 + final)
                result = self.run_pipeline()
                self.assert_counts(result, 4, 4, 12)
                self.assertEqual(result.kind, kind)
                self.assertEqual(result.failures, (ValidationCategory.DISCLOSURE,) * (4 if kind == "fallback" else 3))

    def test_trial_identity_and_conditions(self):
        request = _request(conditions={"actor": "主人"})
        self.script([_success("{"), _success(_fixture().decode())], _reviews())
        with patch.object(pipeline, "generate_scenario", wraps=pipeline.generate_scenario) as generate:
            result = self.run_pipeline(request)
        trials = [call.args[0] for call in generate.call_args_list]
        self.assertEqual(len({request.request_id, *(trial.request_id for trial in trials)}), 3)
        for trial in trials:
            self.assertEqual((trial.case_id, trial.conditions), (request.case_id, request.conditions))
        self.assertEqual(result.parent_request_id, request.request_id)
        self.assertIs(result.trial_request, trials[-1])
        self.assertEqual(result.candidate.request_id, trials[-1].request_id)

    def test_no_previous_content_in_retry(self):
        data = json.loads(_fixture())
        data["public_overview"] = "private_candidate"
        data["world"]["setting"] = "別邸"
        self.script([_success(_raw(data).decode()), _success("private_response"), _success(_fixture().decode())],
                    _reviews())
        result = self.run_pipeline()
        self.assertEqual(result.failures, (ValidationCategory.REFERENCES_ASSETS_CONSTRAINTS, _STRUCTURE))
        for call in self.fake.calls[1:3]:
            self.assertNotIn("private_", call.prompt)
        self.assertEqual(result.trial_request.error_categories, (_STRUCTURE,))

    def test_invalid_parent_and_unexpected_error(self):
        self.script([])
        for request in (object(), ScenarioGenerationRequest("parent", "CASE-002", None, (_STRUCTURE,))):
            with self.assertRaisesRegex(ScenarioGenerationError, "^invalid_request$"):
                self.run_pipeline(request)
        with patch.object(pipeline, "generate_scenario", side_effect=RuntimeError("private")):
            with self.assertRaisesRegex(ScenarioGenerationError, "^generation_unavailable$") as caught:
                self.run_pipeline()
        self.assertTrue(caught.exception.__suppress_context__)
        self.assertEqual(self.events, [])

    def test_cancellation_and_delayed_results(self):
        cancel = Event()
        cancel.set()
        self.script([])
        with self.assertRaisesRegex(ScenarioGenerationError, "^cancelled$"):
            self.run_pipeline(cancelled=cancel)
        self.assertEqual(self.events, [])
        for reviewer in (False, True):
            cancel = Event()
            gate = ResponseGate(deliver_after_cancel=True)
            held = ScriptedResponse(ResultStatus.SUCCESS, _OK.value if reviewer else _fixture().decode(), gate)
            self.script([_success(_fixture().decode())] if reviewer else [held], [held] if reviewer else [])
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(self.run_pipeline, cancelled=cancel)
                try:
                    self.assertTrue(gate.wait_until_started())
                    cancel.set()
                finally:
                    gate.release()
                with self.assertRaisesRegex(ScenarioGenerationError, "^cancelled$"):
                    future.result(timeout=5)
            self.assertEqual(self.events, ["open", "close"] * (2 if reviewer else 1))
        self.script([ScriptedResponse(ResultStatus.CANCELLED)])
        with self.assertRaisesRegex(ScenarioGenerationError, "^cancelled$"):
            self.run_pipeline()
        self.assertEqual(self.fake.call_count, 1)

    def test_cancellation_at_retry_and_fallback_boundaries(self):
        for at in (1, 4):
            cancel = Event()
            self.script([_success("{")] * 4)

            @contextmanager
            def scope():
                with self.open_provider() as provider:
                    yield provider
                if self.fake.call_count == at:
                    cancel.set()

            with patch.object(pipeline, "_fallback") as fallback:
                with self.assertRaisesRegex(ScenarioGenerationError, "^cancelled$"):
                    run_scenario_generation(_request(), scope, cancelled=cancel)
                fallback.assert_not_called()
            self.assertEqual(self.fake.call_count, at)

        cancel = Event()
        self.script([_success("{")] * 4)
        real_route = pipeline.find_required_clue_route

        def cancel_after_validation(scenario):
            route = real_route(scenario)
            cancel.set()
            return route

        with patch.object(pipeline, "find_required_clue_route", side_effect=cancel_after_validation):
            with self.assertRaisesRegex(ScenarioGenerationError, "^cancelled$"):
                self.run_pipeline(cancelled=cancel)

    def test_unavailable_fixed_case(self):
        fixed = json.loads(_FIXED.read_bytes())
        for raw in (b"{", b" " * 131073, _fixture(),
                    _raw(dict(fixed, metadata=dict(fixed["metadata"], source="generated"))),
                    _raw(dict(fixed, disclosure_rules=fixed["disclosure_rules"][:1]))):
            self.script([_success("{")] * 4)
            with patch.object(Path, "open", return_value=BytesIO(raw)):
                with self.assertRaisesRegex(ScenarioGenerationError, "^fallback_unavailable$"):
                    self.run_pipeline()
        for name in ("_FIXED_CASE", "find_required_clue_route"):
            self.script([_success("{")] * 4)
            obj = _FIXED.with_name("missing.json") if name == "_FIXED_CASE" else None
            with patch.object(pipeline, name, obj):
                with self.assertRaisesRegex(ScenarioGenerationError, "^fallback_unavailable$"):
                    self.run_pipeline()

    def test_open_failure_and_call_limits(self):
        self.script([])

        def broken():
            raise RuntimeError("private")

        result = run_scenario_generation(_request(), broken)
        self.assertEqual((result.attempts, result.total_calls, result.failures), (4, 0, (_UNAVAILABLE,) * 4))
        for role, count in ((_GENERATE, 1), (_REVIEW, 4)):
            self.script([_success("{}")] * 2, [_OK] * 4)

            def excess(request, open_provider, **kwargs):
                with open_provider() as provider:
                    provider.generate(LLMRequest("one", _GENERATE, ""))
                    for _ in range(count):
                        provider.generate(LLMRequest("two", role, ""))

            with patch.object(pipeline, "generate_scenario", side_effect=excess):
                with self.assertRaisesRegex(ScenarioGenerationError, "^generation_unavailable$"):
                    self.run_pipeline()
            self.assertEqual(self.fake.call_count, 1 if role is _GENERATE else 4)
        self.script([_success(_fixture().decode())], _reviews())
        with patch.object(pipeline, "MAX_PROVIDER_CALLS", 3):
            with self.assertRaisesRegex(ScenarioGenerationError, "^generation_unavailable$"):
                self.run_pipeline()
        self.assertEqual(self.fake.call_count, 3)

    def test_immutable_separate_outcomes(self):
        manager = GameSessionManager()
        state = manager.new_game(_FIXED)
        self.script([_success("{")] * 4)
        first = self.run_pipeline()
        self.script([_success(_fixture().decode())], _reviews())
        second = self.run_pipeline(_request(conditions={"actor": "主人"}))
        self.assert_counts(second, 1, 1, 3)
        self.assertEqual(manager.get_state(state["session_id"]), state)
        self.assertEqual(first.failures, (_STRUCTURE,) * 4)
        for result in (first, second):
            with self.assertRaises(FrozenInstanceError):
                result.attempts = 0
            self.assertFalse(hasattr(result, "__dict__"))
            for value in ("active_request", "CL-001", "主人", "trial-", "truth"):
                self.assertNotIn(value, repr(result))
