"""VM-2h acceptance checks against the real FW in an isolated worker."""

import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from bridge.framework_runtime import FrameworkRuntime
from scripts.smoke_framework import run_smoke


class FrameworkSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        previous = set(os.environ)
        inherited = {
            "OPENAI_API_KEY": "fixture-host-openai",
            "GEMINI_API_KEY": "fixture-host-gemini",
            "XAI_API_KEY": "fixture-host-xai",
            "ELEVENLABS_API_KEY": "fixture-host-tts",
            "VOICE_MASTER": "fixture-host-voice",
        }
        inherited.update({name: os.environ[name] for name in ("SYSTEMROOT", "WINDIR") if name in os.environ})
        before_worker = inherited.copy()
        with patch("scripts.smoke_framework.subprocess.run", wraps=subprocess.run) as launch:
            cls.report = run_smoke(host=inherited)
        cls.worker_preserved_environment = inherited == before_worker and set(os.environ) == previous
        cls.worker_reaped = launch.call_count == 1
        cls.worker_temp_removed = not launch.call_args.kwargs["cwd"].exists()
        cls.worker_timeout = launch.call_args.kwargs["timeout"]

    def test_fwc_06_real_import_origin(self):
        root = FrameworkRuntime().fw_root
        self.assertEqual(
            Path(self.report["framework_origin"]), root / "framework" / "__init__.py"
        )
        self.assertEqual(self.report["loaded_fw_packages"], ["config", "framework", "llm"])

    def test_fwc_07_real_fw_version(self):
        self.assertEqual(self.report["version"], "6.2.0")
        self.assertEqual(self.report["text_chat_api_version"], "4.2")
        self.assertEqual(self.report["latest_published_release"], "6.1.1")
        self.assertEqual(self.report["public_api_count"], 127)

    def test_fwc_19_corrected_public_text_contract_and_no_factory_calls(self):
        self.assertEqual(
            self.report["text_arguments"],
            [
                "preset", "character_name", "provider", "model",
                "project_root", "max_output_tokens", "response_mode", "structured_output",
            ],
        )
        positional = {"kind": "POSITIONAL_OR_KEYWORD", "default": None}
        keyword = {"kind": "KEYWORD_ONLY", "default": None}
        self.assertEqual(self.report["text_signature"], {
            "preset": positional,
            "character_name": positional,
            "provider": positional,
            "model": positional,
            "project_root": keyword,
            "max_output_tokens": keyword,
            "response_mode": {"kind": "KEYWORD_ONLY", "default": "character"},
            "structured_output": keyword,
        })
        self.assertEqual(
            self.report["text_methods"],
            ["ask_result", "ask", "ask_stream", "reset", "interrupt", "close"],
        )
        self.assertEqual(self.report["text_factory_calls"], 0)
        self.assertEqual(self.report["sdk_client_creations"], 0)

    def test_fwc_20_public_stt_mock(self):
        self.assertEqual(self.report["stt"], "mock_completed")

    def test_fwc_21_public_tts_disabled_without_playback_handoff(self):
        self.assertIn(self.report["tts"], {"unavailable", "skipped"})

    def test_fwc_22_both_voice_sessions_closed_idempotently(self):
        self.assertTrue(self.report["voice_sessions_closed_twice"])
        self.assertEqual(self.report["remaining_threads"], 0)
        self.assertTrue(self.worker_reaped)
        self.assertTrue(self.worker_temp_removed)
        self.assertGreater(self.worker_timeout, 0)

    def test_fwc_24_no_network_sdk_audio_or_actual_env_access(self):
        for key in (
            "network_attempts", "sdk_import_attempts", "sdk_client_creations",
            "audio_attempts", "side_effect_attempts", "actual_dotenv_reads",
        ):
            with self.subTest(counter=key):
                self.assertEqual(self.report[key], 0)
        self.assertTrue(self.report["dotenv_disabled"])
        self.assertTrue(self.report["blank_preserved"])
        self.assertTrue(self.worker_preserved_environment)
