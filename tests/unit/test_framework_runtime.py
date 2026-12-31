"""Framework boundary checks that do not import the real FW in this process."""

import importlib.util
import os
from pathlib import Path
import runpy
import sys
from tempfile import TemporaryDirectory
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

from bridge import framework_runtime
from bridge.config import load_config
from bridge.framework_runtime import FW_PACKAGES, FrameworkRuntime, FrameworkRuntimeError
from bridge.provider_contract import LLMRequest, LLMRole, ResultStatus
from tests.fakes.fake_llm import FakeLLM
from tests.fakes.scripted_response import ScriptedResponse


class FrameworkRuntimeTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.app_root = root / "application"
        self.app_root.mkdir()
        self.fw_root = root / "framework-source"
        self.root = root

    def _runtime(self):
        return FrameworkRuntime(self.app_root, fw_root=self.fw_root)

    def _config(self, environ=None):
        return load_config(
            app_root=self.app_root,
            fw_root=self.fw_root,
            environ={} if environ is None else environ,
        )

    def _package(self, root, name):
        package = root / name
        package.mkdir(parents=True, exist_ok=True)
        source = package / "__init__.py"
        source.write_text("# inert test double\n", encoding="utf-8")
        return source

    def _layout(self):
        for name in FW_PACKAGES:
            self._package(self.fw_root, name)

    def _path_isolated_double(self, runtime, *entries):
        # In-process unit tests inspect only layout, Python resolution, and doubles.
        self.enterContext(patch.object(runtime, "_require_worker"))
        self.enterContext(patch.object(sys, "path", [str(entry) for entry in entries]))

    def test_fwc_01_default_root(self):
        runtime = FrameworkRuntime(self.app_root)
        self.assertEqual(runtime.fw_root, self.app_root / "vendor" / "ai-character-framework_v6.2.0")
        self.assertEqual(
            FrameworkRuntime().app_root, Path(framework_runtime.__file__).resolve().parents[1]
        )

    def test_fwc_02_explicit_root(self):
        redundant = self.fw_root / ".." / self.fw_root.name
        runtime = FrameworkRuntime(self.app_root, fw_root=redundant)
        self.assertEqual(runtime.fw_root, self.fw_root)

    def test_fwc_03_current_directory_independent(self):
        old_cwd = Path.cwd()
        expected = FrameworkRuntime().fw_root
        try:
            os.chdir(self.root)
            self.assertEqual(FrameworkRuntime().fw_root, expected)
            self.assertEqual(self._runtime().fw_root, self.fw_root)
        finally:
            os.chdir(old_cwd)

    def test_fwc_04_missing_framework(self):
        with self.assertRaises(FrameworkRuntimeError) as raised:
            self._runtime().load_framework()
        self.assertEqual(raised.exception.code, "framework_missing")
        self.assertNotIn(str(self.fw_root), str(raised.exception))

    def test_fwc_05_invalid_framework_layout(self):
        self._package(self.fw_root, "framework")
        with self.assertRaisesRegex(FrameworkRuntimeError, "framework_package_invalid"):
            self._runtime().load_framework()

    def test_fwc_08_rejects_wrong_version_of_test_double(self):
        self._layout()
        runtime = self._runtime()
        self._path_isolated_double(runtime)
        test_double = ModuleType("framework")
        test_double.__file__ = str(self.fw_root / "framework" / "__init__.py")
        with patch.object(framework_runtime.importlib, "import_module", return_value=test_double):
            for version in ("6.1.1", "6.9.0"):
                with self.subTest(version=version):
                    test_double.__version__ = version
                    with self.assertRaisesRegex(FrameworkRuntimeError, "framework_version"):
                        runtime.load_framework()

    def test_fwc_09_rejects_competing_fw_packages_before_import(self):
        self._layout()
        runtime = self._runtime()
        # Similar spelling ensures a string-prefix comparison could not pass.
        foreign = self.fw_root.with_name(self.fw_root.name + "-foreign")
        self._path_isolated_double(runtime, foreign)
        for name in FW_PACKAGES:
            with self.subTest(package=name):
                conflicting = self._package(foreign, name)
                importlib.invalidate_caches()
                try:
                    with patch.object(framework_runtime.importlib, "import_module") as imported:
                        with self.assertRaisesRegex(FrameworkRuntimeError, "framework_origin_conflict"):
                            runtime.load_framework()
                        imported.assert_not_called()
                finally:
                    conflicting.unlink()
                    conflicting.parent.rmdir()

    def test_fwc_10_rejects_preloaded_foreign_modules_without_replacement(self):
        self._layout()
        runtime = self._runtime()
        self._path_isolated_double(runtime)
        for name in (*FW_PACKAGES, "config.loader"):
            with self.subTest(module=name):
                foreign_module = ModuleType(name)
                foreign_module.__file__ = str(self.root / "foreign" / f"{name}.py")
                with patch.dict(sys.modules, {name: foreign_module}):
                    with self.assertRaisesRegex(FrameworkRuntimeError, "framework_origin_conflict"):
                        runtime.load_framework()
                    self.assertIs(sys.modules[name], foreign_module)

    def test_fwc_11_import_does_not_load_fw_or_change_environment(self):
        previous = set(os.environ)
        modules = {name: sys.modules.get(name) for name in FW_PACKAGES}
        with patch.object(framework_runtime.importlib, "import_module") as imported:
            with patch.object(Path, "read_text") as read:
                runpy.run_path(framework_runtime.__file__)
            read.assert_not_called()
            imported.assert_not_called()
        self.assertEqual(previous, set(os.environ))
        self.assertEqual(modules, {name: sys.modules.get(name) for name in FW_PACKAGES})

    def test_fwc_12_child_preserves_precedence_and_does_not_mutate_host(self):
        self.fw_root.mkdir()
        (self.fw_root / ".env").write_text(
            "INPUT_LANGUAGE_CODE=ja\nAPP_PRESET=fixture-fw\nOUTPUT_LANGUAGE_CODE=fw\n",
            encoding="utf-8",
        )
        (self.app_root / ".env").write_text(
            "APP_PRESET=text_chat\nOUTPUT_LANGUAGE_CODE=app\n", encoding="utf-8"
        )
        host = {"SYSTEMROOT": "fixture-system", "OUTPUT_LANGUAGE_CODE": "en", "UNKNOWN": "omit"}
        existing = set(os.environ)
        child = self._runtime().worker_environment(
            self._config(host), temp_root=self.root, host=host
        )
        self.assertEqual(child["INPUT_LANGUAGE_CODE"], "ja")
        self.assertEqual(child["APP_PRESET"], "text_chat")
        self.assertEqual(child["OUTPUT_LANGUAGE_CODE"], "en")
        self.assertNotIn("UNKNOWN", child)
        self.assertEqual(set(os.environ), existing)

    def test_fwc_13_blank_overrides_lower_layer_and_credentials_are_stripped(self):
        (self.app_root / ".env").write_text(
            "OPENAI_API_KEY=fixture-private-value\nOUTPUT_LANGUAGE_CODE=ja\n",
            encoding="utf-8",
        )
        host = {"OPENAI_API_KEY": "fixture-host-value", "PATH": "fixture-path"}
        config = self._config({"OPENAI_API_KEY": "", "OUTPUT_LANGUAGE_CODE": ""})
        child = self._runtime().worker_environment(config, temp_root=self.root, host=host)
        self.assertEqual(config.get_secret("OPENAI_API_KEY"), "")
        self.assertEqual(child["OPENAI_API_KEY"], "")
        self.assertEqual(child["OUTPUT_LANGUAGE_CODE"], "")
        self.assertEqual(child["PYTHON_DOTENV_DISABLED"], "1")
        self.assertEqual(child["PYTHONDONTWRITEBYTECODE"], "1")
        self.assertNotIn("PATH", child)
        self.assertNotIn("fixture-host-value", child.values())

    def test_fwc_14_xai_maps_to_public_grok_name(self):
        for provider, expected in (("xai", "grok"), ("gemini", "gemini"), ("openai", "openai")):
            with self.subTest(provider=provider):
                config = self._config({
                    "VOICEMYSTERY_PROVIDER": provider,
                    "VOICEMYSTERY_MODEL": "fixture-model",
                })
                arguments = self._runtime().text_chat_arguments(config)
                self.assertEqual(arguments["provider"], expected)
                self.assertEqual(arguments["model"], "fixture-model")
                self.assertEqual(arguments["project_root"], self.app_root)

    def test_fwc_15_guard_off_blocks_llm_before_loading(self):
        runtime = self._runtime()
        with patch.object(runtime, "load_framework") as load:
            with self.assertRaisesRegex(FrameworkRuntimeError, "real_api_disabled"):
                runtime.create_text_chat_session(self._config())
            load.assert_not_called()

    def test_fwc_16_guard_off_blocks_real_stt_before_loading(self):
        runtime = self._runtime()
        with patch.object(runtime, "load_framework") as load:
            with self.assertRaisesRegex(FrameworkRuntimeError, "real_api_disabled"):
                runtime.create_voice_input_session(self._config(), real=True)
            load.assert_not_called()

    def test_fwc_17_application_guard_overrides_fw_tts_flags(self):
        config = self._config({
            "FRAMEWORK_VOICE_OUTPUT_REAL_TTS": "1",
            "FRAMEWORK_VOICE_OUTPUT_ALLOW_PROVIDER_EXECUTION": "1",
        })
        runtime = self._runtime()
        with patch.object(runtime, "load_framework") as load:
            with self.assertRaisesRegex(FrameworkRuntimeError, "real_api_disabled"):
                runtime.create_voice_output_session(config, real=True)
            load.assert_not_called()
        child = runtime.worker_environment(config, temp_root=self.root, host={})
        self.assertEqual(child["FRAMEWORK_VOICE_OUTPUT_REAL_TTS"], "0")
        self.assertEqual(child["FRAMEWORK_VOICE_OUTPUT_ALLOW_PROVIDER_EXECUTION"], "0")

    def test_fwc_18_guard_on_still_cannot_enable_offline_real_execution(self):
        config = self._config({
            "VOICEMYSTERY_ALLOW_REAL_API": "1",
            "FRAMEWORK_VOICE_OUTPUT_REAL_TTS": "1",
            "FRAMEWORK_VOICE_OUTPUT_ALLOW_PROVIDER_EXECUTION": "1",
        })
        runtime = self._runtime()
        with patch.object(runtime, "load_framework") as load:
            for action in (
                lambda: runtime.create_text_chat_session(config),
                lambda: runtime.create_voice_input_session(config, real=True),
                lambda: runtime.create_voice_output_session(config, real=True),
            ):
                with self.assertRaisesRegex(FrameworkRuntimeError, "offline_execution_only"):
                    action()
            load.assert_not_called()

    def test_fwc_23_factory_exception_has_no_raw_values(self):
        marker = "fixture-private-input"

        def fail(**kwargs):
            raise RuntimeError(marker + repr(kwargs))

        runtime = self._runtime()
        double = SimpleNamespace(create_voice_input_session=fail)
        with patch.object(runtime, "load_framework", return_value=double):
            with self.assertRaises(FrameworkRuntimeError) as raised:
                runtime.create_voice_input_session(self._config({"OPENAI_API_KEY": marker}))
        self.assertEqual(raised.exception.code, "framework_voice_input_failed")
        self.assertNotIn(marker, repr(raised.exception))
        self.assertIsNone(raised.exception.__context__)

    def test_fwc_25_test_fake_needs_no_installed_framework(self):
        runtime = self._runtime()
        config = self._config()
        role = LLMRole.INTENT_ANALYZER
        fake = FakeLLM({role: [ScriptedResponse(ResultStatus.SUCCESS, "fixture response")]})
        with patch.object(runtime, "load_framework") as load:
            result = fake.generate(LLMRequest("test-request", role, "synthetic input"))
            self.assertEqual(result.value, "fixture response")
            with self.assertRaisesRegex(FrameworkRuntimeError, "real_api_disabled"):
                runtime.create_text_chat_session(config)
            load.assert_not_called()
        self.assertFalse(self.fw_root.exists())
