"""Offline configuration checks CFG-01 through CFG-25."""

import builtins
import json
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

from bridge.config import ConfigurationError, load_config
from bridge import config as config_module
from bridge.session_ipc import _voice_status
from types import SimpleNamespace


class ConfigurationTests(unittest.TestCase):
    def setUp(self):
        for target in (
            "socket.socket.connect",
            "socket.socket.connect_ex",
            "socket.socket.sendto",
            "socket.create_connection",
            "socket.getaddrinfo",
        ):
            guard = self.enterContext(
                patch(target, side_effect=AssertionError("Network access during configuration"))
            )
            self.addCleanup(guard.assert_not_called)

        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.app = root / "app"
        self.fw = root / "fw"
        self.app.mkdir()
        self.fw.mkdir()

    def test_public_voice_status_uses_gates_without_exposing_values(self):
        env = {
            "OPENAI_API_KEY": "private-stt-key",
            "ELEVENLABS_API_KEY": "private-tts-key",
            "VOICE_MASTER": '[{"id": "private-voice-id"}]',
        }
        controller = SimpleNamespace(voice=None, resolve_test_audio=None)
        for gates, expected in (
            ({}, ("execution_disabled", "execution_disabled")),
            ({"VOICEMYSTERY_ALLOW_REAL_API": "1"}, ("not_connected", "execution_disabled")),
            ({"VOICEMYSTERY_ALLOW_REAL_API": "1", "FRAMEWORK_VOICE_OUTPUT_REAL_TTS": "1",
              "FRAMEWORK_VOICE_OUTPUT_ALLOW_PROVIDER_EXECUTION": "1"}, ("not_connected", "not_connected")),
        ):
            with self.subTest(gates=gates), patch("bridge.session_ipc.load_config", return_value=self.load(env | gates)):
                result = _voice_status(controller)
                self.assertEqual((result["stt"]["availability"], result["tts"]["availability"]), expected)
                self.assertEqual((result["stt"]["settings"], result["tts"]["settings"]), ("configured", "configured"))
                self.assertNotIn("private-", json.dumps(result))

    def test_missing_or_invalid_voice_settings_never_claim_connection(self):
        controller = SimpleNamespace(voice=None, resolve_test_audio=None)
        for settings, expected in (
            ({}, "not_configured"),
            ({"ELEVENLABS_API_KEY": "synthetic", "VOICE_MASTER": "[]"}, "not_configured"),
            ({"ELEVENLABS_API_KEY": "synthetic", "VOICE_MASTER": "invalid"}, "not_configured"),
            ({"FRAMEWORK_VOICE_OUTPUT_PROVIDER": "do-not-expose"}, "unsupported_provider"),
        ):
            with self.subTest(settings=settings), patch("bridge.session_ipc.load_config", return_value=self.load(settings)):
                result = _voice_status(controller)
                self.assertEqual(result["stt"]["availability"], "not_configured")
                self.assertEqual(result["tts"]["availability"], expected)
                self.assertNotIn("do-not-expose", json.dumps(result))

    def write_env(self, root, text):
        (root / ".env").write_text(text, encoding="utf-8")

    def load(self, environ=None):
        return load_config(
            app_root=self.app,
            fw_root=self.fw,
            environ={} if environ is None else environ,
        )

    def test_cfg_01_safe_defaults(self):
        config = self.load()
        self.assertEqual(config.provider, "openai")
        self.assertEqual(config.app_preset, "text_chat")
        self.assertEqual((config.input_language_code, config.output_language_code), ("ja", "ja"))
        self.assertEqual(config.framework_voice_output_provider, "elevenlabs")
        self.assertFalse(config.allow_real_api)
        self.assertFalse(config.allow_real_tts)

    def test_cfg_02_framework_file(self):
        self.write_env(self.fw, "VOICEMYSTERY_MODEL=fw-model\n")
        config = self.load()
        self.assertEqual(config.model, "fw-model")
        self.assertEqual(config.public_summary()["settings"]["VOICEMYSTERY_MODEL"]["source"], "fw_env")

    def test_cfg_03_application_file_wins(self):
        self.write_env(self.fw, "VOICEMYSTERY_MODEL=fw-model\n")
        self.write_env(self.app, "VOICEMYSTERY_MODEL=app-model\n")
        config = self.load()
        self.assertEqual(config.model, "app-model")
        self.assertEqual(config.public_summary()["settings"]["VOICEMYSTERY_MODEL"]["source"], "app_env")

    def test_cfg_04_environment_wins(self):
        self.write_env(self.fw, "VOICEMYSTERY_MODEL=fw-model\n")
        self.write_env(self.app, "VOICEMYSTERY_MODEL=app-model\n")
        config = self.load({"VOICEMYSTERY_MODEL": "environment-model"})
        self.assertEqual(config.model, "environment-model")
        self.assertEqual(config.public_summary()["settings"]["VOICEMYSTERY_MODEL"]["source"], "environment")

    def test_cfg_05_explicit_empty_shadows_lower_priority(self):
        self.write_env(self.fw, "OPENAI_API_KEY=synthetic-fw-value\n")
        self.write_env(self.app, "OPENAI_API_KEY=\n")
        for environment, source in (({}, "app_env"), ({"OPENAI_API_KEY": ""}, "environment")):
            with self.subTest(source=source):
                config = self.load(environment)
                self.assertEqual(config.get_secret("OPENAI_API_KEY"), "")
                self.assertEqual(
                    config.public_summary()["settings"]["OPENAI_API_KEY"],
                    {"source": source, "has_value": False},
                )
        self.write_env(self.app, "VOICEMYSTERY_MODEL=app-model\n")
        self.assertEqual(self.load({"VOICEMYSTERY_MODEL": ""}).model, "gpt-6-luna")

    def test_cfg_06_fake_configuration_without_keys(self):
        config = self.load({"VOICEMYSTERY_PROVIDER": "gemini", "VOICEMYSTERY_MODEL": "fixture-model"})
        self.assertEqual(config.model, "fixture-model")
        self.assertEqual(config.get_secret("GEMINI_API_KEY"), "")
        self.assertFalse(config.allow_real_api)

    def test_cfg_07_key_does_not_enable_real_api(self):
        config = self.load({"OPENAI_API_KEY": "synthetic-openai-value"})
        self.assertFalse(config.allow_real_api)

    def test_cfg_08_invalid_application_flags(self):
        for value in ("", "true", "2", " 1", "yes"):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ConfigurationError, "VOICEMYSTERY_ALLOW_REAL_API"):
                    self.load({"VOICEMYSTERY_ALLOW_REAL_API": value})

    def test_cfg_09_invalid_provider(self):
        for provider in ("grok", "unknown", ""):
            with self.subTest(provider=provider):
                with self.assertRaisesRegex(ConfigurationError, "VOICEMYSTERY_PROVIDER"):
                    self.load({"VOICEMYSTERY_PROVIDER": provider})

    def test_cfg_10_openai_default_model(self):
        self.assertEqual(self.load({"VOICEMYSTERY_PROVIDER": "openai"}).model, "gpt-6-luna")
        self.assertEqual(self.load({"VOICEMYSTERY_MODEL": "  "}).model, "gpt-6-luna")
        for model in ("gpt-4o-mini", "gpt-6-luna"):
            with self.subTest(model=model):
                self.assertEqual(self.load({"VOICEMYSTERY_MODEL": model}).model, model)

    def test_cfg_11_other_providers_require_model(self):
        for provider in ("gemini", "xai"):
            for model in ({}, {"VOICEMYSTERY_MODEL": ""}):
                with self.subTest(provider=provider, model=model):
                    with self.assertRaisesRegex(ConfigurationError, "VOICEMYSTERY_MODEL"):
                        self.load({"VOICEMYSTERY_PROVIDER": provider, **model})

    def test_cfg_12_explicit_model_and_framework_alias(self):
        config = self.load({"VOICEMYSTERY_PROVIDER": "xai", "VOICEMYSTERY_MODEL": "chosen-model"})
        self.assertEqual(config.model, "chosen-model")
        self.assertEqual(config.provider, "xai")
        self.assertEqual(config.framework_provider, "grok")

    def test_cfg_13_missing_files_and_framework_directory(self):
        self.fw.rmdir()
        config = self.load({"APP_PRESET": "fixture-preset"})
        self.assertEqual(config.app_preset, "fixture-preset")
        self.assertFalse((self.app / ".env").exists())
        self.assertFalse(self.fw.exists())

    def test_cfg_14_no_current_directory_dependency(self):
        self.write_env(self.app, "VOICEMYSTERY_MODEL=app-model\n")
        self.write_env(self.fw, "VOICEMYSTERY_MODEL=fw-model\n")
        other = self.app.parent / "other"
        other.mkdir()
        self.write_env(other, "VOICEMYSTERY_MODEL=cwd-model\n")
        old_directory = Path.cwd()
        try:
            os.chdir(other)
            self.assertEqual(self.load().model, "app-model")
        finally:
            os.chdir(old_directory)

    def test_cfg_15_does_not_mutate_environment(self):
        self.write_env(self.app, "OPENAI_API_KEY=synthetic-value\n")
        with patch.dict(os.environ, {"VOICEMYSTERY_MODEL": "launch-model"}, clear=True):
            before = dict(os.environ)
            config = load_config(app_root=self.app, fw_root=self.fw)
            self.assertEqual(config.get_secret("OPENAI_API_KEY"), "synthetic-value")
            self.assertEqual(config.model, "launch-model")
            self.assertEqual(dict(os.environ), before)

    def test_cfg_16_diagnostics_redact_private_data(self):
        names = (
            "OPENAI_API_KEY", "GEMINI_API_KEY", "XAI_API_KEY", "ELEVENLABS_API_KEY", "VOICE_MASTER"
        )
        secrets = {name: f"synthetic-private-value-{index}" for index, name in enumerate(names)}
        config = self.load(secrets)
        summary = config.public_summary()
        for name, value in secrets.items():
            with self.subTest(setting=name):
                self.assertEqual(config.get_secret(name), value)
                for rendered in (repr(config), str(config), json.dumps(summary)):
                    self.assertNotIn(value, rendered)
                self.assertEqual(summary["settings"][name], {"source": "environment", "has_value": True})

    def test_cfg_17_error_redacts_value(self):
        self.write_env(self.app, "OPENAI_API_KEY=synthetic-private-marker\n")
        with self.assertRaises(ConfigurationError) as raised:
            self.load({"VOICEMYSTERY_PROVIDER": "synthetic-private-marker"})
        self.assertNotIn("synthetic-private-marker", str(raised.exception))
        self.assertNotIn("synthetic-private-marker", repr(raised.exception))

    def test_cfg_18_application_gate_blocks_real_tts(self):
        config = self.load({
            "FRAMEWORK_VOICE_OUTPUT_REAL_TTS": "1",
            "FRAMEWORK_VOICE_OUTPUT_ALLOW_PROVIDER_EXECUTION": "1",
            "ELEVENLABS_API_KEY": "synthetic-tts-value",
        })
        self.assertFalse(config.allow_real_tts)

    def test_cfg_19_both_framework_gates_are_required(self):
        for enabled in ("FRAMEWORK_VOICE_OUTPUT_REAL_TTS", "FRAMEWORK_VOICE_OUTPUT_ALLOW_PROVIDER_EXECUTION"):
            with self.subTest(enabled=enabled):
                self.assertFalse(self.load({"VOICEMYSTERY_ALLOW_REAL_API": "1", enabled: "1"}).allow_real_tts)

    def test_cfg_20_all_gates_enable_permission_without_connecting(self):
        config = self.load({
            "VOICEMYSTERY_ALLOW_REAL_API": "1",
            "FRAMEWORK_VOICE_OUTPUT_REAL_TTS": "1",
            "FRAMEWORK_VOICE_OUTPUT_ALLOW_PROVIDER_EXECUTION": "1",
            "OPENAI_API_KEY": "synthetic-openai-value",
            "ELEVENLABS_API_KEY": "synthetic-tts-value",
        })
        self.assertTrue(config.allow_real_api)
        self.assertTrue(config.allow_real_tts)

    def test_cfg_21_bad_files_fail_safely(self):
        for content in ("OPENAI_API_KEY\n", 'OPENAI_API_KEY="synthetic-private-marker\n'):
            with self.subTest(syntax=content != "OPENAI_API_KEY\n"):
                self.write_env(self.app, content)
                with self.assertRaisesRegex(ConfigurationError, "app_env configuration at line 1") as raised:
                    self.load()
                self.assertNotIn("synthetic-private-marker", str(raised.exception))
        (self.app / ".env").write_bytes(b"\xff")
        with self.assertRaisesRegex(ConfigurationError, "Cannot read app_env configuration") as raised:
            self.load()
        self.assertIsNone(raised.exception.__context__)

    def test_cfg_22_variable_interpolation_disabled(self):
        self.write_env(self.app, "VOICEMYSTERY_MODEL=${OPENAI_API_KEY}\n")
        config = self.load({"OPENAI_API_KEY": "synthetic-private-marker"})
        self.assertEqual(config.model, "${OPENAI_API_KEY}")

    def test_cfg_23_unknown_settings_excluded(self):
        self.write_env(self.fw, "URL_OVERRIDE=untrusted-value\n")
        config = self.load({"DEVICE_OVERRIDE": "ignored-value"})
        self.assertFalse(hasattr(config, "URL_OVERRIDE"))
        summary = config.public_summary()["settings"]
        self.assertNotIn("URL_OVERRIDE", summary)
        self.assertNotIn("DEVICE_OVERRIDE", summary)
        with self.assertRaises(ConfigurationError):
            config.get_secret("URL_OVERRIDE")

    def test_cfg_24_import_and_load_are_offline(self):
        original_import = builtins.__import__

        def guard_provider_import(name, *args, **kwargs):
            if name.split(".")[0] in {"framework", "openai", "google", "xai_sdk", "elevenlabs"}:
                self.fail("Imported a framework or provider package")
            return original_import(name, *args, **kwargs)

        with patch("builtins.__import__", side_effect=guard_provider_import):
            with patch.object(Path, "read_text", side_effect=AssertionError("Read a file on import")):
                fresh_module = runpy.run_path(config_module.__file__)
            config = fresh_module["load_config"](app_root=self.app, fw_root=self.fw, environ={})
        self.assertFalse(config.allow_real_api)

    def test_cfg_25_python_default_and_explicit_path(self):
        default_python = self.app / ".venv" / "Scripts" / "python.exe"
        self.assertEqual(self.load().python_executable, default_python)
        self.assertEqual(self.load({"VOICEMYSTERY_PYTHON": ""}).python_executable, default_python)
        absolute_python = self.app.parent / "tools" / "python.exe"
        self.assertEqual(
            self.load({"VOICEMYSTERY_PYTHON": str(absolute_python)}).python_executable,
            absolute_python,
        )
        self.assertEqual(
            self.load({"VOICEMYSTERY_PYTHON": "tools/python.exe"}).python_executable,
            self.app / "tools" / "python.exe",
        )
