"""Offline tests for the dry-run, Fake, and guarded live trial paths."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from bridge.provider_contract import LLMRole, ResultStatus
from game.game_session import GameSessionManager
from scripts import trial_scenario_generation as trial
from tests.fakes.fake_llm import FakeLLM
from tests.fakes.scripted_response import ScriptedResponse


_REAL_SETUP = trial._real_provider


def _fake(text=None):
    response = (ScriptedResponse(ResultStatus.SUCCESS, text) if text is not None
                else ScriptedResponse(ResultStatus.PROVIDER_ERROR))
    return FakeLLM({LLMRole.SCENARIO_GENERATOR: [response]})


class ScenarioTrialTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.root = Path(temp).resolve() / "result"
        self.enterContext(patch.object(trial, "_OUTPUT_ROOT", self.root))
        self.real = self.enterContext(patch.object(trial, "_real_provider"))
        self.env = self.enterContext(patch.object(trial.os, "environ", {"VOICEMYSTERY_ALLOW_REAL_API": "0"}))
        self.enterContext(patch("bridge.config.load_config", side_effect=AssertionError("Private config read")))
        self.enterContext(patch("bridge.framework_runtime.FrameworkRuntime._load_framework",
                                side_effect=AssertionError("Real FW load")))
        self.enterContext(patch("socket.socket", side_effect=AssertionError("Network forbidden")))

    def invoke(self, *args):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                status = trial.main(args)
            except SystemExit as exc:
                status = exc.code
        return status, out.getvalue(), err.getvalue()

    def run_fake(self, *args):
        status, stdout, stderr = self.invoke("--fake", *args)
        self.assertFalse(stderr)
        summary = json.loads(stdout)
        return status, summary, Path(summary["output_dir"])

    def test_default_and_explicit_dry_run(self):
        """SGR-P07–P12."""
        for args, count in (((), 5), (("--dry-run", "--trial", "5"), 1)):
            with self.subTest(args=args), patch.object(trial, "generate_scenario") as generate:
                status, stdout, stderr = self.invoke(*args)
                self.assertEqual((status, stderr), (0, ""))
                result = json.loads(stdout)
                self.assertEqual(result["mode"], "dry-run")
                self.assertEqual(result["planned_requests"], count)
                self.assertEqual(result["generation_requests"], 0)
                self.assertEqual(result["output_root"], str(self.root))
                for record in result["trials"]:
                    self.assertGreater(record["prompt_utf8_bytes"], record["prompt_characters"])
                    self.assertNotIn("prompt", record)
                generate.assert_not_called()
        self.assertFalse(self.root.exists())
        self.real.assert_not_called()

    def test_fake_fixtures_results_and_exact_candidate_bytes(self):
        """SGR-P13–P14, SGR-P18, SGR-P30–P31, SGR-P38, SGR-P40."""
        manager = GameSessionManager()
        original = manager.new_game(trial._ROOT / "scenarios" / "fixed" / "case_001.json")
        with patch.object(GameSessionManager, "new_game", side_effect=AssertionError("Game start forbidden")):
            status, summary, dest = self.run_fake()
        self.assertEqual(manager.get_state(original["session_id"]), original)
        self.assertEqual((status, summary["passed"], summary["app_generation_requests"]), (0, 2, 2))
        self.assertEqual(summary["external_http_requests"], 0)
        self.assertEqual(
            {p.name for p in dest.iterdir()},
            {"summary.json", "trial_01_result.json", "trial_02_result.json",
             "trial_01_candidate.json", "trial_02_candidate.json"},
        )
        for number, case in ((1, "002"), (2, "003")):
            record = json.loads((dest / f"trial_{number:02d}_result.json").read_bytes())
            self.assertEqual(record["case_id"], f"CASE-{case}")
            self.assertEqual(record["mode"], "fake")
            self.assertEqual(record["generation_requests"], 1)
            self.assertEqual(record["common_validation"], "PASS")
            self.assertEqual(record["generated_validation"], "PASS")
            self.assertEqual([record[key] for key in ("input_tokens", "output_tokens", "total_tokens")], [None] * 3)
            self.assertGreaterEqual(record["elapsed_seconds"], 0)
            expected = (trial._ROOT / "tests" / "fixtures" / "valid" / f"case_{case}.json").read_bytes()
            self.assertEqual((dest / record["candidate_file"]).read_bytes(), expected)

    def test_failed_common_and_generated_validation_are_separated(self):
        """SGR-P15–P16, SGR-P32–P33, SGR-P39."""
        fixture = (trial._ROOT / "tests/fixtures/valid/case_002.json").read_bytes()
        wrong = json.loads(fixture)
        wrong["truth"]["actor_id"] = "elena"
        for payload, option, common, generated, code in (
            ("{bad", (), "FAIL", "NOT_RUN", "invalid_json"),
            ("{bad", ("--save-unvalidated",), "FAIL", "NOT_RUN", "invalid_json"),
            (json.dumps(wrong), (), "PASS", "FAIL", "generation_condition_mismatch"),
        ):
            fake = _fake(payload)
            with self.subTest(code=code, option=option), patch.object(trial, "_fake_provider", return_value=fake):
                status, _, dest = self.run_fake("--trial", "1", *option)
            self.assertEqual(status, 1)
            record = json.loads((dest / "trial_01_result.json").read_bytes())
            self.assertEqual((record["candidate"], record["common_validation"], record["generated_validation"]),
                             ("PASS", common, generated))
            self.assertEqual(record["error_code"], code)
            self.assertEqual(fake.call_count, 1)
            if option:
                self.assertEqual(record["candidate_file"], "trial_01_unvalidated.json")
                self.assertEqual((dest / record["candidate_file"]).read_bytes(), payload.encode())
            else:
                self.assertIsNone(record["candidate_file"])
                self.assertFalse(list(dest.glob("*candidate*")) or list(dest.glob("*unvalidated*")))

    def test_provider_failure_no_retry_and_no_later_validation(self):
        """SGR-P17, SGR-P27, SGR-P39."""
        fake = _fake()
        with patch.object(trial, "_fake_provider", return_value=fake), patch.object(trial, "validate_generated_scenario") as validate:
            status, summary, dest = self.run_fake("--trial", "1")
        self.assertEqual((status, summary["failed"], fake.call_count), (1, 1, 1))
        record = json.loads((dest / "trial_01_result.json").read_bytes())
        self.assertEqual((record["candidate"], record["common_validation"], record["generated_validation"]),
                         ("FAIL", "NOT_RUN", "NOT_RUN"))
        self.assertEqual(record["error_code"], "provider_error")
        validate.assert_not_called()

    def test_refuses_unapproved_or_incomplete_real_arguments(self):
        """SGR-P19–P21, SGR-P28."""
        self.assertEqual(self.invoke("--real")[0], 2)
        self.assertEqual(self.invoke("--real", "--confirm-real", "--trial", "1")[0], 2)
        self.env["VOICEMYSTERY_ALLOW_REAL_API"] = "1"  # In-memory CLI gate only.
        self.assertEqual(self.invoke("--real", "--trial", "1")[0], 2)
        self.real.assert_not_called()
        self.assertFalse(self.root.exists())

    def test_approved_real_path_is_mocked_and_separate(self):
        """SGR-P22, SGR-P28–P29, SGR-P36."""
        status, _, fake_dir = self.run_fake("--trial", "1")
        self.assertEqual(status, 0)
        self.env["VOICEMYSTERY_ALLOW_REAL_API"] = "1"  # Mocked provider; no FW or SDK.
        payload = json.loads((fake_dir / "trial_01_candidate.json").read_bytes())
        payload["metadata"]["id"] = "CASE-101"
        fake = _fake(json.dumps(payload))
        self.real.return_value = ("openai", "fixture-model", fake)
        worker = SimpleNamespace(flags=SimpleNamespace(isolated=True), dont_write_bytecode=True)
        with patch.object(trial, "sys", worker):
            status, stdout, stderr = self.invoke("--real", "--confirm-real", "--trial", "1")
        self.assertEqual((status, stderr), (0, ""))
        report = json.loads(stdout)
        dest = Path(report["output_dir"])
        self.assertTrue(dest.name.startswith("real-"))
        self.assertTrue(fake_dir.name.startswith("fake-"))
        self.assertIsNone(report["external_http_requests"])
        self.assertEqual(fake.call_count, 1)
        record = json.loads((dest / "trial_01_result.json").read_bytes())
        self.assertEqual((record["mode"], record["case_id"], record["provider"], record["model"]),
                         ("real", "CASE-101", "openai", "fixture-model"))
        self.assertNotIn("VOICEMYSTERY_ALLOW_REAL_API", (dest / "trial_01_result.json").read_text(encoding="utf-8"))

    def test_real_configuration_error_is_redacted_before_any_generation(self):
        """SGR-P36–P37."""
        self.env["VOICEMYSTERY_ALLOW_REAL_API"] = "1"
        self.real.side_effect = ValueError("synthetic-private-secret")
        with (patch.object(trial, "sys", SimpleNamespace(flags=SimpleNamespace(isolated=True),
                                                        dont_write_bytecode=True, stderr=StringIO())) as worker,
              patch.object(trial, "generate_scenario") as generate):
            status, stdout, _ = self.invoke("--real", "--confirm-real", "--trial", "1")
        self.assertEqual((status, stdout), (2, ""))
        self.assertEqual(worker.stderr.getvalue().strip(), "real_trial_configuration_invalid")
        generate.assert_not_called()
        self.assertFalse(self.root.exists())

    def test_real_setup_reuses_config_and_rejects_missing_credentials(self):
        """SGR-P22, SGR-P28, SGR-P36."""
        config = SimpleNamespace(
            allow_real_api=True, provider="xai", framework_provider="grok", model="fixture-model",
            get_secret=lambda name: "synthetic-key",
        )
        from bridge.text_conversation import FrameworkTextProvider

        with patch("bridge.config.load_config", return_value=config) as load:
            setup = self.real
            provider_name, model, adapter = _REAL_SETUP()
            self.assertEqual((provider_name, model), ("xai", "fixture-model"))
            self.assertIsInstance(adapter, FrameworkTextProvider)
            self.assertIs(adapter._config, config)
            config.get_secret = lambda name: ""
            with self.assertRaisesRegex(RuntimeError, "^framework_text_authentication_required$"):
                _REAL_SETUP()
            self.assertEqual(load.call_count, 2)
            setup.assert_not_called()

    def test_wrong_duplicate_and_too_many_trials(self):
        """SGR-P23–P26."""
        for args in (
            ("--dry-run", "--real"), ("--fake", "--trial", "3"), ("--trial", "6"),
            ("--trial", "1", "--trial", "1"),
            tuple(arg for n in range(1, 7) for arg in ("--trial", str(n))),
            ("--trial", "synthetic-private-value"),
        ):
            with self.subTest(args=args):
                status, stdout, stderr = self.invoke(*args)
                self.assertEqual((status, stdout), (2, ""))
                self.assertEqual(stderr.strip(), "invalid_arguments; use --help")
        self.assertFalse(self.root.exists())
        self.real.assert_not_called()

    def test_option_abbreviations_never_reach_real_preparation_or_generation(self):
        self.env["VOICEMYSTERY_ALLOW_REAL_API"] = "1"  # Mock environment only.
        for args in (
            ("--r", "--c", "--t", "1"),
            ("--r", "--confirm-real", "--trial", "1"),
            ("--re", "--confirm-real", "--trial", "1"),
            ("--real", "--c", "--trial", "1"),
            ("--real", "--confirm", "--trial", "1"),
            ("--real", "--confirm-real", "--t", "1"),
            ("--real", "--confirm-real", "--trial", "1", "--save"),
            ("--fa", "--trial", "1"),
            ("--dry", "--trial", "1"),
        ):
            with self.subTest(args=args), patch.object(trial, "generate_scenario") as generate:
                status, stdout, stderr = self.invoke(*args)
                self.assertEqual((status, stdout, stderr.strip()), (2, "", "invalid_arguments; use --help"))
                self.real.assert_not_called()
                generate.assert_not_called()
        self.assertFalse(self.root.exists())

    def test_validation_unavailable_is_recorded_without_passing_or_retrying(self):
        secret = "synthetic-private-validation-error"
        raw = (trial._ROOT / "tests/fixtures/valid/case_002.json").read_bytes()
        provider = _fake(raw.decode("utf-8"))
        with (patch.object(trial, "_fake_provider", return_value=provider),
              patch("game.generated_scenario_validation.parse_validated_scenario",
                    side_effect=RuntimeError(secret)) as parse):
            status, summary, dest = self.run_fake("--trial", "1")
        self.assertEqual(status, 1)
        self.assertEqual((summary["trials"], summary["passed"], summary["failed"]), (1, 0, 1))
        self.assertEqual(summary["validation_unavailable"], 1)
        self.assertEqual(summary["app_generation_requests"], 1)
        self.assertEqual(provider.call_count, 1)
        parse.assert_called_once_with(raw)
        record = json.loads((dest / "trial_01_result.json").read_bytes())
        self.assertEqual(record["error_code"], "validation_unavailable")
        self.assertEqual(record["validation_category"], "validation_unavailable")
        self.assertEqual((record["candidate"], record["common_validation"], record["generated_validation"]),
                         ("PASS", "UNAVAILABLE", "NOT_RUN"))
        self.assertIsNone(record["candidate_file"])
        self.assertNotIn(secret, json.dumps(summary))
        for file in dest.iterdir():
            self.assertNotIn(secret.encode(), file.read_bytes())

    def test_existing_run_is_never_overwritten(self):
        """SGR-P34."""
        self.root.mkdir()
        dest = self.root / "fake-sameid"
        dest.mkdir()
        marker = dest / "summary.json"
        marker.write_bytes(b"existing bytes")
        with patch.object(trial, "uuid4", return_value=Mock(hex="sameid")):
            status, stdout, stderr = self.invoke("--fake", "--trial", "1")
        self.assertEqual((status, stdout, stderr.strip()), (1, "", "trial_execution_failed"))
        self.assertEqual(marker.read_bytes(), b"existing bytes")

    def test_generated_provider_exception_is_not_copied_into_diagnostics(self):
        """SGR-P36–P37."""
        provider = Mock()
        provider.generate.side_effect = RuntimeError("synthetic-private-secret")
        with patch.object(trial, "_fake_provider", return_value=provider):
            status, summary, dest = self.run_fake("--trial", "1")
        self.assertEqual((status, summary["failed"]), (1, 1))
        for file in dest.iterdir():
            self.assertNotIn(b"synthetic-private-secret", file.read_bytes())
        provider.generate.assert_called_once()

    def test_artifact_root_is_git_ignored(self):
        """SGR-P35."""
        result = subprocess.run(
            ["git", "check-ignore", "artifacts/scenario_generation_trials/probe/summary.json"],
            cwd=trial._ROOT, capture_output=True, check=True,
        )
        self.assertIn(b"scenario_generation_trials", result.stdout)
