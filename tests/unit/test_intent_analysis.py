"""Validate the intent prompt, strict result contract, and role isolation offline."""

import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from bridge.framework_runtime import FrameworkRuntime
from bridge.intent_analysis import IntentAnalyzer, IntentAnalysisError
from bridge.provider_contract import LLMRequest, LLMRole, ProviderResult, ResultStatus
from bridge.text_conversation import FrameworkTextProvider
from game.game_session import GameSessionManager
from tests.fakes.fake_llm import FakeLLM
from tests.fakes.scripted_response import ScriptedResponse

_CASE = Path(__file__).resolve().parents[2] / "scenarios" / "fixed" / "case_001.json"
_ROLE = LLMRole.INTENT_ANALYZER
_QUESTION = "書斎を開けるのに何を使いましたか。"


def _result(**changes):
    return dict(intent_ids=["ask_key"], referenced_clue_ids=["CL-001"],
                interaction_style="polite", confidence=0.8) | changes


def _fake(*responses):
    return FakeLLM({_ROLE: [ScriptedResponse(ResultStatus.SUCCESS, raw) for raw in responses]})


class IntentAnalysisTests(unittest.TestCase):
    def setUp(self):
        manager = GameSessionManager()
        session_id = manager.new_game(_CASE)["session_id"]
        self.state = manager.start_investigation(session_id, 0)
        self.vocabulary = manager.get_intent_vocabulary(session_id)

    def assert_invalid(self, raw):
        with self.assertRaises(IntentAnalysisError) as raised:
            IntentAnalyzer(_fake(raw)).analyze(self.state, _QUESTION, self.vocabulary)
        self.assertEqual(raised.exception.code, "reply_invalid")

    def test_case_001_single_multiple_and_empty_classifications_preserve_order(self):
        cases = (
            (_QUESTION, ["ask_key"], 1),
            ("出入りの際にどの鍵を手に取りましたか。", ["ask_study_access", "ask_key"], 0.01),
            ("この屋敷の庭に何の花がありますか。", [], 0),
        )
        provider = _fake(*(json.dumps(_result(intent_ids=ids, confidence=score)) for _, ids, score in cases))
        for question, ids, score in cases:
            with self.subTest(question=question):
                result = IntentAnalyzer(provider).analyze(self.state, question, self.vocabulary)
                self.assertEqual(result.intent_ids, tuple(ids))
                self.assertEqual(result.referenced_clue_ids, ("CL-001",))
                self.assertEqual(result.confidence, score)
        self.assertEqual(provider.call_count, 3)

    def test_input_contains_only_allowlisted_current_values(self):
        self.state.update(truth="private truth", persona="private persona", history="private history")
        vocabulary = tuple(dict(intent, condition="private condition") for intent in self.vocabulary)
        provider = _fake(json.dumps(_result()))
        IntentAnalyzer(provider).analyze(self.state, _QUESTION, vocabulary)
        request, = provider.calls
        self.assertIs(request.role, _ROLE)
        self.assertEqual(json.loads(request.prompt), {
            "question": _QUESTION,
            "public_overview": self.state["public_overview"],
            "location": self.state["location"],
            "character": {key: self.state["character"][key] for key in ("name", "role")},
            "evidence": [{"id": "CL-001", "title": self.state["clues"][0]["title"],
                          "text": self.state["clues"][0]["canonical_evidence"]}],
            "intents": list(self.vocabulary),
        })
        for private in ("private", "CL-005", "CASE-001", self.state["session_id"]):
            self.assertNotIn(private, request.prompt)

    def test_unknown_unacquired_and_duplicate_ids_reject_the_entire_result(self):
        for changes in (
            {"intent_ids": ["ask_key", "ask_unknown"]}, {"intent_ids": ["ask_key", "ask_key"]},
            {"referenced_clue_ids": ["CL-001", "CL-005"]}, {"referenced_clue_ids": ["CL-999"]},
            {"referenced_clue_ids": ["CL-001", "CL-001"]},
            {"intent_ids": "ask_key"}, {"intent_ids": [[]]}, {"referenced_clue_ids": [1]},
        ):
            with self.subTest(changes=changes):
                self.assert_invalid(json.dumps(_result(**changes)))

    def test_array_sizes_and_all_interaction_styles(self):
        self.state["clues"] = [dict(self.state["clues"][0], id=f"CL-{number:03d}") for number in range(1, 7)]
        intents = [intent["id"] for intent in self.vocabulary]
        clues = [clue["id"] for clue in self.state["clues"]]
        for style in ("neutral", "polite", "empathetic", "accusatory", "contradiction"):
            provider = _fake(json.dumps(_result(intent_ids=intents[:4], referenced_clue_ids=clues[:5], interaction_style=style)))
            result = IntentAnalyzer(provider).analyze(self.state, _QUESTION, self.vocabulary)
            self.assertEqual((result.intent_ids, result.referenced_clue_ids, result.interaction_style),
                             (tuple(intents[:4]), tuple(clues[:5]), style))
        self.assert_invalid(json.dumps(_result(intent_ids=intents[:5])))
        self.assert_invalid(json.dumps(_result(referenced_clue_ids=clues)))
        for style in ("other", ["polite"], None):
            self.assert_invalid(json.dumps(_result(interaction_style=style)))

    def test_invalid_confidence_including_nonfinite_and_rounding_boundaries(self):
        for token in ("true", "false", "null", '"0.5"', "[]", "-0.01", "2", "NaN", "Infinity", "-Infinity",
                      "1e9999", "1.0000000000000001", "-1e-9999"):
            with self.subTest(confidence=token):
                raw = json.dumps(_result(confidence=None)).replace('"confidence": null', f'"confidence": {token}')
                self.assert_invalid(raw)

    def test_invalid_json_missing_extra_duplicate_keys_and_nonobject(self):
        valid = json.dumps(_result())
        cases = ("{", "[]", "null", valid + " {}", json.dumps(_result(extra=0)),
                 valid[:-1] + ',"intent_ids":[]}', *(json.dumps({k: v for k, v in _result().items() if k != key})
                                                     for key in _result()))
        for raw in cases:
            with self.subTest(raw=raw):
                self.assert_invalid(raw)

    def test_failure_mismatched_result_id_and_provider_exception_are_sanitized(self):
        for generate in (Mock(return_value=ProviderResult("other", ResultStatus.SUCCESS, json.dumps(_result()))),
                         Mock(return_value=ProviderResult("other", ResultStatus.CANCELLED)),
                         Mock(side_effect=ValueError("private diagnostics"))):
            with self.assertRaises(IntentAnalysisError) as raised:
                IntentAnalyzer(SimpleNamespace(generate=generate)).analyze(self.state, _QUESTION, self.vocabulary)
            self.assertEqual(str(raised.exception), "conversation_unavailable")


class IntentFrameworkBoundaryTests(unittest.TestCase):
    def test_off_gate_denies_analyzer_without_loading_configuration_or_framework(self):
        request = LLMRequest("intent-test", _ROLE, "public context")
        with (patch.dict("bridge.text_conversation.os.environ", {"VOICEMYSTERY_ALLOW_REAL_API": "0"}),
              patch("bridge.text_conversation.load_config") as load,
              patch.object(FrameworkRuntime, "live_text_session") as session):
            verdict = FrameworkTextProvider().generate(request)
        self.assertIs(verdict.status, ResultStatus.PROVIDER_ERROR)
        load.assert_not_called()
        session.assert_not_called()

    def test_analyzer_and_responder_create_separate_closed_sessions_with_distinct_prompts(self):
        runtime = FrameworkRuntime()
        adapter = FrameworkTextProvider()
        adapter._runtime = runtime
        adapter._config = SimpleNamespace(allow_real_api=True, framework_provider="openai", model="test-model",
                                          get_secret=lambda key: "test-only-value")
        worker = SimpleNamespace(flags=SimpleNamespace(isolated=True), dont_write_bytecode=True)
        root_paths, system_prompts, sessions = [], [], []

        def create(**arguments):
            root = arguments["project_root"]
            root_paths.append(root)
            system_prompts.append((root / "characters" / "voice_mystery" / "system.txt").read_text(encoding="utf-8"))
            session = Mock()
            session.ask_result.return_value = SimpleNamespace(is_completed=True, text="{}")
            sessions.append(session)
            return session

        framework = SimpleNamespace(create_text_chat_session=create)
        with (patch.dict("bridge.text_conversation.os.environ", {"VOICEMYSTERY_ALLOW_REAL_API": "1"}),
              patch("bridge.framework_runtime.sys", worker),
              patch.object(runtime, "_load_framework", return_value=framework),
              patch.object(runtime, "verify_loaded_origins")):
            for role in (_ROLE, LLMRole.CHARACTER_RESPONDER):
                result = adapter.generate(LLMRequest(str(role), role, "public data"))
                self.assertIs(result.status, ResultStatus.SUCCESS)
        self.assertEqual(len(sessions), 2)
        self.assertNotEqual(root_paths[0], root_paths[1])
        self.assertIn("intent_ids", system_prompts[0])
        self.assertIn("used_fact_ids", system_prompts[1])
        self.assertIn("insufficient", system_prompts[1])
        self.assertNotIn("reply_text", system_prompts[1])
        for session in sessions:
            session.ask_result.assert_called_once_with("public data")
            session.close.assert_called_once_with()
