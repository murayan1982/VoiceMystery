"""Offline FW facade checks for the scenario generator role."""

import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from bridge.framework_runtime import FrameworkRuntime, FrameworkRuntimeError, _TEXT_SYSTEM_PROMPTS
from bridge.provider_contract import LLMRequest, LLMRole, ResultStatus
from bridge.text_conversation import FrameworkTextProvider

_GENERATOR = LLMRole.SCENARIO_GENERATOR
_ISOLATED = SimpleNamespace(flags=SimpleNamespace(isolated=True), dont_write_bytecode=True)


def _config(*, allow=True, secret="fixture-only"):
    return SimpleNamespace(allow_real_api=allow, framework_provider="openai", model="fixture-model",
                           get_secret=lambda name: secret)


class ScenarioGeneratorRuntimeTests(unittest.TestCase):
    def test_generator_and_existing_role_prompts(self):
        """SGR-P01–P03."""
        expected = {
            _GENERATOR: "事件候補",
            LLMRole.CHARACTER_RESPONDER: "used_fact_ids",
            LLMRole.INTENT_ANALYZER: "referenced_clue_ids",
            LLMRole.DEDUCTION_ANALYZER: "中立語彙",
        }
        runtime = FrameworkRuntime()
        system_prompts = []

        def create(**kwargs):
            root = kwargs["project_root"]
            system_prompts.append((root / "characters/voice_mystery/system.txt").read_text(encoding="utf-8"))
            return Mock()

        fw = Mock()
        fw.create_text_chat_session.side_effect = create
        with (patch.dict(os.environ, {"VOICEMYSTERY_ALLOW_REAL_API": "0"}),
              patch("bridge.framework_runtime.sys", _ISOLATED),
              patch.object(runtime, "_load_framework", return_value=fw),
              patch.object(runtime, "verify_loaded_origins"),
              patch("socket.socket", side_effect=AssertionError("Network forbidden")) as socket):
            for role, text in expected.items():
                with self.subTest(role=role), runtime.live_text_session(_config(), role=role):
                    self.assertIn(text, system_prompts[-1])
                    self.assertEqual(system_prompts[-1], _TEXT_SYSTEM_PROMPTS[role])
            socket.assert_not_called()
        self.assertEqual(len(set(system_prompts)), 4)
        self.assertIn("単一JSONオブジェクトのみ", system_prompts[0])
        self.assertNotIn("deduction_rules", system_prompts[0])

    def test_trial_limits_reach_only_the_luna_public_factory(self):
        runtime = FrameworkRuntime()
        config = _config()
        config.model = "gpt-6-luna"
        fw = Mock()
        with (patch("bridge.framework_runtime.sys", _ISOLATED),
              patch.object(runtime, "_load_framework", return_value=fw),
              patch.object(runtime, "verify_loaded_origins"),
              patch("socket.socket", side_effect=AssertionError("Network forbidden")) as socket):
            for role, limit in ((LLMRole.SCENARIO_GENERATOR, 8192), (LLMRole.SCENARIO_REVIEWER, 2048),
                                (LLMRole.INTENT_ANALYZER, 1000), (LLMRole.CHARACTER_RESPONDER, 1000),
                                (LLMRole.DEDUCTION_ANALYZER, 1000)):
                with self.subTest(role=role), runtime.live_text_session(config, role=role, max_output_tokens=limit):
                    kwargs = fw.create_text_chat_session.call_args.kwargs
                    self.assertEqual(kwargs["max_output_tokens"], limit)
                    self.assertEqual(kwargs["model"], "gpt-6-luna")
                    self.assertNotIn("response_mode", kwargs)
                    self.assertNotIn("structured_output", kwargs)
            with runtime.live_text_session(config, role=_GENERATOR):
                kwargs = fw.create_text_chat_session.call_args.kwargs
                self.assertNotIn("max_output_tokens", kwargs)
                self.assertNotIn("structured_output", kwargs)
            for provider, model in (("openai", "gpt-4o-mini"), ("gemini", "fixture-model")):
                config.framework_provider, config.model = provider, model
                with self.assertRaises(FrameworkRuntimeError):
                    with runtime.live_text_session(config, role=_GENERATOR, max_output_tokens=8192):
                        self.fail("Unsupported trial settings reached the factory")
                with runtime.live_text_session(config, role=_GENERATOR):
                    self.assertNotIn("max_output_tokens", fw.create_text_chat_session.call_args.kwargs)
            self.assertEqual(fw.create_text_chat_session.call_count, 8)
            socket.assert_not_called()

    def test_unknown_role_and_invalid_settings_fail_before_fw(self):
        """SGR-P04, SGR-P28."""
        runtime = FrameworkRuntime()
        with (patch("bridge.framework_runtime.sys", _ISOLATED),
              patch.object(runtime, "_load_framework") as load):
            with self.assertRaisesRegex(FrameworkRuntimeError, "^framework_text_role_unsupported$"):
                with runtime.live_text_session(_config(), role="unsupported_role"):
                    self.fail("unsupported role reached a session")
            for config, code in (
                (_config(allow=False), "real_api_disabled"),
                (_config(secret="  "), "framework_text_authentication_required"),
            ):
                with self.subTest(code=code), self.assertRaisesRegex(FrameworkRuntimeError, f"^{code}$"):
                    runtime.validate_live_text_config(config)
            load.assert_not_called()

    def test_one_fresh_session_per_generation_and_close_on_all_outcomes(self):
        """SGR-P05–P06."""
        runtime = FrameworkRuntime()
        adapter = FrameworkTextProvider(config=_config())
        adapter._runtime = runtime
        roots = []
        sessions = []

        def create(**kwargs):
            self.assertEqual((kwargs["provider"], kwargs["model"]), ("openai", "fixture-model"))
            roots.append(kwargs["project_root"])
            session = Mock()
            index = len(sessions)
            if index == 2:
                session.ask_result.side_effect = RuntimeError("synthetic secret text")
            else:
                session.ask_result.return_value = SimpleNamespace(is_completed=index == 0, text="{}")
            sessions.append(session)
            return session

        fw = Mock()
        fw.create_text_chat_session.side_effect = create
        # No real API enable flag. Only the injected configuration permits entry into mocked FW.
        with (patch.dict(os.environ, {"VOICEMYSTERY_ALLOW_REAL_API": ""}),
              patch("bridge.framework_runtime.sys", _ISOLATED),
              patch.object(runtime, "_load_framework", return_value=fw),
              patch.object(runtime, "verify_loaded_origins"),
              patch("bridge.text_conversation.load_config", side_effect=AssertionError("configuration reload")),
              patch("socket.socket", side_effect=AssertionError("Network forbidden"))):
            for index, status in enumerate((ResultStatus.SUCCESS, ResultStatus.PROVIDER_ERROR,
                                            ResultStatus.PROVIDER_ERROR)):
                request = LLMRequest(f"id-{index}", _GENERATOR, f"current trial prompt {index}")
                result = adapter.generate(request)
                self.assertIs(result.status, status)
                sessions[index].ask_result.assert_called_once_with(request.prompt)
                sessions[index].close.assert_called_once_with()
        self.assertEqual(len(roots), len(set(roots)))
        self.assertTrue(all(isinstance(root, Path) and not root.exists() for root in roots))
