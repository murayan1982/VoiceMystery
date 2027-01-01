"""Offline trial limits and IPC integration through the existing Fake providers."""

from contextlib import nullcontext
from io import StringIO
import json
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from bridge import session_ipc
from bridge.provider_contract import LLMRequest, LLMRole, ResultStatus
from bridge.text_conversation import FrameworkTextProvider, TextConversation
from bridge.trial_control import P2Continuation, TrialControl, generator_input
from game.scenario_generation_prompt import generation_output
from game.scenario_store import ScenarioStore
from tests.fakes.fake_llm import FakeLLM
from tests.fakes.scripted_response import ResponseGate
from tests.unit.test_scenario_game_start import _provider
from tests.unit.test_scenario_generation_pipeline import _success


GEN = LLMRole.SCENARIO_GENERATOR
REVIEW = LLMRole.SCENARIO_REVIEWER
INTENT = LLMRole.INTENT_ANALYZER
REPLY = LLMRole.CHARACTER_RESPONDER
DEDUCTION = LLMRole.DEDUCTION_ANALYZER


def _config(**overrides):
    values = dict(allow_real_api=True, framework_provider="openai", model="gpt-6-luna", explicit_generator_model=True,
                  get_secret=lambda key: "fixture-secret")
    return SimpleNamespace(**(values | overrides))


def _response(text="{}", finish="stop", usage=None):
    return SimpleNamespace(is_completed=True, finish_reason=finish, text=text, usage=usage)


class _LegacyFakeTrial(TrialControl):
    """Retain historical isolated limit and retry tests without a production P2 grant."""

    def _start_p2(self):
        self._record("start")


class TrialLimitsTests(unittest.TestCase):
    def setUp(self):
        self.log = StringIO()
        self.ask = Mock(return_value=_response())
        self.config = _config()
        self.cancelled = Event()

    def begin(self, phase="P2", case_id=None):
        self.trial = _LegacyFakeTrial(phase, self.log)
        self.assertTrue(self.trial.begin_case(case_id, self.cancelled))

    def send(self, role=GEN, prompt="fixture-private-prompt"):
        return self.trial.call(LLMRequest("test", role, prompt), self.config, self.ask)

    def test_explicit_phase_and_exclusive_log(self):
        self.assertIsNone(TrialControl.from_environment({}, self.config))
        with TemporaryDirectory() as folder:
            env = dict(VOICEMYSTERY_TRIAL_PHASE="P2", VOICEMYSTERY_TRIAL_DIR=folder,
                       VOICEMYSTERY_PROVIDER="openai", VOICEMYSTERY_MODEL="gpt-6-luna",
                       VOICEMYSTERY_ALLOW_REAL_API="1")
            for key, value in (("VOICEMYSTERY_TRIAL_PHASE", "P4"), ("VOICEMYSTERY_MODEL", ""),
                               ("VOICEMYSTERY_ALLOW_REAL_API", "0"), ("VOICEMYSTERY_PROVIDER", "xai")):
                with self.subTest(key=key), self.assertRaises(ValueError):
                    TrialControl.from_environment(env | {key: value}, self.config)
            with self.assertRaises(ValueError):
                TrialControl.from_environment(env, self.config)
            self.assertFalse(list(Path(folder).iterdir()))
            grant = P2Continuation("fake-review", "CASE-002", 1, 3)
            with patch("bridge.trial_control._p2_directory", return_value=Path(folder)):
                control = TrialControl.from_environment(env, self.config, continuation=grant)
                self.assertEqual((control.calls, control.remaining), (7, 507_336_000))
                with self.assertRaises(FileExistsError):
                    TrialControl.from_environment(env, self.config, continuation=grant)
                control.close()
                with self.assertRaises(FileExistsError):
                    TrialControl.from_environment(env, self.config, continuation=grant)
            self.assertEqual([f.name for f in Path(folder).iterdir()], ["VM-6l-P2.jsonl"])

    def test_p2_continuation_is_bound_to_the_approved_ledger_and_case(self):
        with self.assertRaises(ValueError):
            TrialControl("P2", self.log)
        grant = P2Continuation("fake-review", "CASE-002", 1, 3)
        directory = Path(self.enterContext(TemporaryDirectory()))
        env = dict(VOICEMYSTERY_TRIAL_PHASE="P2", VOICEMYSTERY_TRIAL_DIR=str(directory),
                   VOICEMYSTERY_PROVIDER="openai", VOICEMYSTERY_MODEL="gpt-6-luna",
                   VOICEMYSTERY_ALLOW_REAL_API="1")
        with patch("bridge.trial_control._p2_directory", return_value=directory):
            with self.assertRaises(ValueError):
                TrialControl.from_environment(env | {"VOICEMYSTERY_TRIAL_DIR": str(directory.parent)},
                                              self.config, continuation=grant)
            control = TrialControl.from_environment(env, self.config, continuation=grant)
            self.addCleanup(control.close)
            self.assertTrue(control.begin_case(None, self.cancelled))
            request = LLMRequest("test", GEN, "fixture", case_id="CASE-002")
            self.assertIsNotNone(control.call(request, self.config, self.ask))
            for _ in range(3):
                self.assertIsNotNone(control.call(LLMRequest("review", REVIEW, "fixture", case_id="CASE-002"), self.config, self.ask))
            self.assertIsNone(control.call(request, self.config, self.ask))
            self.assertEqual((control.calls, self.ask.call_count), (11, 4))
            rows = [json.loads(line) for line in (directory / "VM-6l-P2.jsonl").read_text().splitlines()]
            self.assertEqual((rows[0]["prior_generator"], rows[0]["prior_reviewer"]), (6, 1))
            self.assertEqual(rows[0]["prior_reserved_nano_usd"], 92_664_000)
            self.assertEqual(rows[-1]["reason"], "call_limit")

    def test_continuation_rejects_missing_or_wrong_id_at_each_stage(self):
        from tests.unit.test_generated_scenario_validation import _fixture
        from tests.unit.test_scenario_generation_pipeline import _reviews

        fake = FakeLLM({GEN: [_success(_fixture().decode())], REVIEW: _reviews()})
        from game.scenario_generation import ScenarioGenerationRequest
        from game.scenario_generation_pipeline import run_scenario_generation
        run_scenario_generation(ScenarioGenerationRequest("test", "CASE-002"), lambda: nullcontext(fake))
        self.assertEqual([request.case_id for request in fake.calls], ["CASE-002"] * 4)
        grant = P2Continuation("fake-review", "CASE-002", 1, 3)
        for index, original in enumerate(fake.calls):
            for case in (None, "CASE-003"):
                with self.subTest(stage=index, case=case), TemporaryDirectory() as folder:
                    env = dict(VOICEMYSTERY_TRIAL_PHASE="P2", VOICEMYSTERY_TRIAL_DIR=folder,
                               VOICEMYSTERY_PROVIDER="openai", VOICEMYSTERY_MODEL="gpt-6-luna",
                               VOICEMYSTERY_ALLOW_REAL_API="1")
                    with patch("bridge.trial_control._p2_directory", return_value=Path(folder)):
                        control = TrialControl.from_environment(env, self.config, continuation=grant)
                    try:
                        self.assertTrue(control.begin_case(None, Event()))
                        ask = Mock(return_value=_response())
                        for request in fake.calls[:index]:
                            self.assertIsNotNone(control.call(request, self.config, ask))
                        before = (control.calls, control.remaining)
                        invalid = LLMRequest(original.request_id, original.role, original.prompt, case_id=case)
                        self.assertIsNone(control.call(invalid, self.config, ask))
                        self.assertTrue(control.stopped)
                        self.assertIsNone(control.call(original, self.config, ask))
                        self.assertEqual((control.calls, control.remaining), before)
                        self.assertEqual(ask.call_count, index)
                        rows = [json.loads(line) for line in (Path(folder) / "VM-6l-P2.jsonl").read_text().splitlines()]
                        self.assertEqual(rows[-1]["reason"], "case_mismatch")
                        self.assertEqual(sum(row["event"] == "reserved" for row in rows), index)
                    finally:
                        control.close()

    def test_continuation_record_failure_and_wrong_case_stop_before_send(self):
        grant = P2Continuation("fake-review", "CASE-002", 1, 3)
        for failure in ("fsync", "case"):
            directory = Path(self.enterContext(TemporaryDirectory()))
            env = dict(VOICEMYSTERY_TRIAL_PHASE="P2", VOICEMYSTERY_TRIAL_DIR=str(directory),
                       VOICEMYSTERY_PROVIDER="openai", VOICEMYSTERY_MODEL="gpt-6-luna",
                       VOICEMYSTERY_ALLOW_REAL_API="1")
            with patch("bridge.trial_control._p2_directory", return_value=directory):
                control = TrialControl.from_environment(env, self.config, continuation=grant)
                self.addCleanup(control.close)
                self.assertTrue(control.begin_case(None, Event()))
                if failure == "fsync":
                    request = LLMRequest("test", GEN, "fixture", case_id="CASE-002")
                    with patch("bridge.trial_control.os.fsync", side_effect=OSError), self.assertRaises(OSError):
                        control.call(request, self.config, self.ask)
                else:
                    request = LLMRequest("test", GEN, "fixture", case_id="CASE-003")
                    self.assertIsNone(control.call(request, self.config, self.ask))
                self.assertTrue(control.stopped)
                self.assertIsNone(control.call(request, self.config, self.ask))
                self.ask.assert_not_called()
                with self.assertRaises(FileExistsError):
                    TrialControl.from_environment(env, self.config, continuation=grant)

    def test_p2_boundaries(self):
        self.begin()
        for case in range(2):
            if case:
                self.assertTrue(self.trial.begin_case(None, Event()))
            for _ in range(4):
                self.assertIsNotNone(self.send())
                for _ in range(3):
                    self.assertIsNotNone(self.send(REVIEW))
        self.assertEqual(self.ask.call_count, 32)
        self.assertEqual(self.trial.calls, 32)
        self.assertIsNone(self.send())
        self.assertFalse(self.trial.begin_case(None, Event()))
        self.assertEqual(self.ask.call_count, 32)

    def test_p2_per_case_limits(self):
        self.begin()
        for _ in range(4):
            self.send()
        self.assertIsNone(self.send())
        self.assertTrue(self.cancelled.is_set())
        self.assertEqual(self.ask.call_count, 4)

    def test_third_case_blocked_even_with_unused_calls(self):
        self.begin()
        self.assertTrue(self.trial.begin_case(None, Event()))
        self.assertFalse(self.trial.begin_case(None, Event()))
        self.assertIsNone(self.send())
        self.ask.assert_not_called()

    def test_p3_question_limit_without_model_calls(self):
        self.begin("P3", "CASE-002")
        for _ in range(10):
            self.assertTrue(self.trial.question())
        self.assertTrue(self.trial.begin_case("CASE-002", Event()))
        self.assertFalse(self.trial.question())
        self.assertIsNone(self.send(INTENT))
        self.ask.assert_not_called()

    def test_p3_limits_and_reload(self):
        self.begin("P3", "CASE-002")
        for i in range(2):
            case_id = f"CASE-{i+2:03d}"
            self.assertTrue(self.trial.begin_case(case_id, Event()))
            for _ in range(10):
                self.assertTrue(self.trial.question())
                self.assertIsNotNone(self.send(INTENT))
                self.assertIsNotNone(self.send(REPLY))
            self.assertIsNotNone(self.send(DEDUCTION))
        self.assertEqual(self.ask.call_count, 42)
        self.assertTrue(self.trial.begin_case("CASE-002", Event()))
        self.assertFalse(self.trial.question())
        self.assertIsNone(self.send(DEDUCTION))
        self.assertEqual(self.ask.call_count, 42)

    def test_p3_repeated_deduction_and_wrong_role(self):
        self.begin("P3", "CASE-002")
        self.assertIsNotNone(self.send(DEDUCTION))
        self.assertIsNone(self.send(DEDUCTION))
        self.assertEqual(self.ask.call_count, 1)
        self.begin("P3", "CASE-002")
        self.assertIsNone(self.send(GEN))
        self.assertEqual(self.ask.call_count, 1)

    def test_budget_and_input_fail_before_send(self):
        self.begin()
        self.trial.remaining = 3 * (8000 * 125 + 8192 * 500)
        limit = 2 * (8000 - generator_input("", generation_output()))
        self.assertEqual(generator_input("a" * limit, generation_output()), 8000)
        self.assertIsNotNone(self.send(prompt="a" * limit))
        self.assertEqual(self.trial.remaining, 0)
        self.assertIsNone(self.send(REVIEW))
        self.assertEqual(self.ask.call_count, 1)
        self.begin()
        self.assertIsNone(self.send(prompt="a" * (limit + 1)))
        self.assertEqual(self.ask.call_count, 1)
        self.begin()
        self.trial.remaining = 3 * (8000 * 125 + 8192 * 500) - 1
        self.assertIsNone(self.send(prompt="a" * limit))
        self.assertEqual(self.ask.call_count, 1)
        self.assertEqual(self.trial.calls, 0)

    def test_missing_usage_retains_reservation_and_redacts(self):
        self.begin()
        self.assertIsNotNone(self.send())
        remaining = self.trial.remaining
        self.ask.return_value = _response(usage=SimpleNamespace(input_tokens=44, output_tokens=12))
        self.assertIsNotNone(self.send(REVIEW))
        rows = [json.loads(line) for line in self.log.getvalue().splitlines()]
        finished = [row for row in rows if row["event"] == "finished"]
        self.assertIsNone(finished[0]["input_tokens"])
        self.assertIsNone(finished[0]["output_tokens"])
        self.assertEqual(finished[0]["remaining_nano_usd"], remaining)
        self.assertEqual((finished[1]["input_tokens"], finished[1]["output_tokens"]), (44, 12))
        self.assertIsNone(finished[1]["http_attempts"])
        self.assertIsNone(finished[1]["billed_usd"])
        self.assertNotIn("fixture-", self.log.getvalue())

    def test_failed_calls_are_charged_and_stop(self):
        for result in [_response(finish="length"), _response(finish="unknown"), _response(""),
                       _response(finish="refused"), RuntimeError("fixture-secret")]:
            with self.subTest(kind=type(result)):
                self.cancelled = Event()
                self.begin()
                self.ask.reset_mock()
                self.ask.side_effect = [result]
                self.assertIsNone(self.send())
                self.assertTrue(self.cancelled.is_set())
                self.assertIsNone(self.send())
                self.assertEqual(self.ask.call_count, 1)
                self.assertEqual(self.trial.calls, 1)
                self.assertLess(self.trial.remaining, 600_000_000)
        self.assertNotIn("fixture-", self.log.getvalue())

    def test_failed_reservation_log_prevents_send(self):
        self.begin()
        with patch.object(self.log, "write", side_effect=OSError("fixture-secret")):
            with self.assertRaises(OSError):
                self.send()
        self.assertTrue(self.trial.stopped)
        self.assertTrue(self.cancelled.is_set())
        self.assertIsNone(self.send())
        self.ask.assert_not_called()

    def test_actual_usage_outside_limit_stops(self):
        for input_tokens, output_tokens in ((8001, 1), (8, 8193)):
            self.cancelled = Event()
            self.begin()
            self.ask.return_value = _response(usage=SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens))
            self.assertIsNone(self.send())
            self.assertTrue(self.cancelled.is_set())
            self.assertEqual(self.trial.calls, 1)

    def test_wrong_model_and_cancellation(self):
        self.begin()
        self.config = _config(model="gpt-4o-mini")
        self.assertIsNone(self.send())
        self.ask.assert_not_called()
        self.config = _config()
        self.cancelled = Event()
        self.begin()
        self.cancelled.set()
        self.assertIsNone(self.send())
        self.ask.assert_not_called()


class TrialIPCIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.events = Queue()
        self.store = ScenarioStore(Path(self.enterContext(TemporaryDirectory())) / "generated")
        self.log = StringIO()
        self.enterContext(patch.dict("os.environ", {"VOICEMYSTERY_ALLOW_REAL_API": "1"}))
        self.enterContext(patch("socket.socket", side_effect=AssertionError("Offline only")))

    def setup_controller(self, fake, phase="P2", *, trial=None):
        self.trial = trial if trial is not None else _LegacyFakeTrial(phase, self.log)
        provider = FrameworkTextProvider(config=_config(), trial=self.trial)

        def ask(request, *, max_output_tokens, **kwargs):
            self.assertEqual("structured_output" in kwargs, request.role is GEN)
            response = fake.generate(request)
            return _response(response.value, "stop" if response.status is ResultStatus.SUCCESS else "error")

        self.enterContext(patch.object(provider, "_ask", side_effect=ask))
        self.controller = session_ipc._Controller(
            TextConversation(provider), self.events, trial=self.trial, store=self.store,
            voice_config=_config(), open_provider=lambda: nullcontext(provider),
        )
        self.addCleanup(self.controller.worker.join, 3)
        self.addCleanup(self.controller.stop)

    def send(self, command, payload, request_id="start", state=None):
        envelope = dict(protocol_version=1, request_id=request_id, command=command, payload=payload,
                        session_id=state["session_id"] if state else None,
                        expected_state_version=state["state_version"] if state else None)
        return session_ipc._handle(self.controller, json.dumps(envelope).encode())[0]

    def terminal(self):
        event, value = self.events.get(timeout=3)
        self.assertEqual(event, "completion")
        return self.controller.complete(*value)

    def test_trial_startup_disables_audio_factories(self):
        with TemporaryDirectory() as directory:
            env = dict(VOICEMYSTERY_TRIAL_PHASE="P2", VOICEMYSTERY_TRIAL_DIR=directory,
                       VOICEMYSTERY_PROVIDER="openai", VOICEMYSTERY_MODEL="gpt-6-luna")
            with (patch.dict("os.environ", env), patch.object(session_ipc, "load_config", return_value=_config()),
                  patch.object(session_ipc, "configured_stt") as stt,
                  patch.object(session_ipc, "configured_tts") as tts,
                  patch.object(session_ipc, "_read_requests", side_effect=lambda events: events.put(("eof", None)))):
                self.assertEqual(session_ipc.main(store=self.store), 1)
                grant = P2Continuation("fake-review", "CASE-002", 1, 3)
                with patch("bridge.trial_control._p2_directory", return_value=Path(directory)):
                    self.assertEqual(session_ipc.main(store=self.store, continuation=grant), 0)
                stt.assert_not_called()
                tts.assert_not_called()
                self.assertEqual(session_ipc.main(store=self.store), 1)

    def test_continuation_stops_at_first_rejection_without_saving(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        env = dict(VOICEMYSTERY_TRIAL_PHASE="P2", VOICEMYSTERY_TRIAL_DIR=str(directory),
                   VOICEMYSTERY_PROVIDER="openai", VOICEMYSTERY_MODEL="gpt-6-luna",
                   VOICEMYSTERY_ALLOW_REAL_API="1")
        grant = P2Continuation("fake-review", "CASE-002", 1, 3)
        with patch("bridge.trial_control._p2_directory", return_value=directory):
            control = TrialControl.from_environment(env, _config(), continuation=grant)
        self.addCleanup(control.close)
        fake = FakeLLM({GEN: [_success("{")]})
        self.setup_controller(fake, trial=control)
        self.assertIsNone(self.send("new_generated_game", {"conditions": {}}))
        self.assertEqual(self.terminal()["payload"]["code"], "cancelled")
        self.assertTrue(control.stopped)
        self.assertEqual((fake.call_count, control.calls), (1, 8))
        self.assertFalse(list(self.store._root.rglob("*.json")))
        rows = [json.loads(line) for line in (directory / "VM-6l-P2.jsonl").read_text().splitlines()]
        self.assertEqual(rows[-1]["reason"], "diagnostic_rejected")
        self.assertEqual(rows[-2]["action"], "stop")
        self.assertEqual(self.send("new_generated_game", {"conditions": {}}, "next")["payload"]["code"], "cancelled")

    def test_quality_retry_then_adoption(self):
        from tests.unit.test_generated_scenario_validation import _fixture
        from tests.unit.test_scenario_generation_pipeline import _reviews
        fake = FakeLLM({GEN: [_success("{"), _success(_fixture().decode())], REVIEW: _reviews()})
        self.setup_controller(fake)
        self.assertIsNone(self.send("new_generated_game", {"conditions": {}}))
        self.assertEqual(self.terminal()["payload"]["scenario_id"], "CASE-002")
        self.assertEqual(fake.call_count, 5)
        self.assertFalse(self.trial.stopped)
        rows = [json.loads(line) for line in self.log.getvalue().splitlines()]
        self.assertEqual([row["trial"] for row in rows if row["event"] == "finished"], [1, 2, 2, 2, 2])
        self.assertEqual(rows[-1]["case_id"], "CASE-002")
        checks = [row for row in rows if row["event"] == "validation"]
        self.assertEqual((checks[1]["trial"], checks[1]["stage"], checks[1]["code"], checks[1]["action"]),
                         (1, "structure", "invalid_json", "retry"))
        self.assertEqual(checks[1]["json_diagnostic"], {
            "kind": "expected_quoted_key", "line": 1, "column": 2, "position": 1,
            "characters": 1, "bytes": 1, "code_fence": False, "starts_object": True, "ends_object": False,
        })
        self.assertEqual([row["stage"] for row in checks if row["trial"] == 2],
                         ["generation", "structure", "references_assets_constraints", "reachability",
                          "semantic", "fairness", "disclosure"])
        self.assertEqual([row["reviewer"] for row in checks[-3:]], ["accepted"] * 3)
        self.assertNotIn("fixture-secret", self.log.getvalue())
        self.assertNotIn("truth", self.log.getvalue())
        self.assertNotIn("ask_key_record", self.log.getvalue())

    def test_invalid_json_log_excludes_raw_candidate(self):
        raw = '{"fixture-secret":\n NaN}'
        fake = FakeLLM({GEN: [_success(raw)] * 4})
        self.setup_controller(fake)
        self.assertIsNone(self.send("new_generated_game", {"conditions": {}}))
        self.assertEqual(self.terminal()["payload"]["code"], "cancelled")
        self.assertEqual(fake.call_count, 4)
        rows = [json.loads(line) for line in self.log.getvalue().splitlines()]
        failures = [row for row in rows if row.get("code") == "invalid_json"]
        self.assertEqual([row["trial"] for row in failures], [1, 2, 3, 4])
        self.assertTrue(all(row["json_diagnostic"]["kind"] == "non_finite" for row in failures))
        self.assertNotIn("fixture-secret", self.log.getvalue())
        self.assertNotIn("NaN", self.log.getvalue())

    def test_diagnostic_failure_stops_before_review(self):
        fake = _provider()
        self.setup_controller(fake)
        with patch.object(self.trial, "validation", side_effect=OSError("fixture-secret")):
            self.assertIsNone(self.send("new_generated_game", {"conditions": {}}))
            self.assertEqual(self.terminal()["payload"]["code"], "cancelled")
        self.assertEqual(fake.call_count, 1)
        self.assertTrue(self.trial.stopped)
        self.assertTrue(self.events.empty())
        self.assertNotIn("fixture-secret", self.log.getvalue())

    def test_provider_failure_stops_before_retry_or_fallback(self):
        from tests.fakes.scripted_response import ScriptedResponse
        fake = FakeLLM({GEN: [ScriptedResponse(ResultStatus.PROVIDER_ERROR)]})
        self.setup_controller(fake)
        self.assertIsNone(self.send("new_generated_game", {"conditions": {}}))
        self.assertEqual(self.terminal()["payload"]["code"], "cancelled")
        self.assertEqual(fake.call_count, 1)
        self.assertTrue(self.trial.stopped)
        self.assertEqual(self.send("new_generated_game", {"conditions": {}}, "next")["payload"]["code"], "cancelled")
        self.assertTrue(self.events.empty())

    def test_cancel_while_worker_is_active(self):
        gate = ResponseGate()
        self.addCleanup(gate.close)
        fake = _provider(gate=gate)
        self.setup_controller(fake)
        self.assertIsNone(self.send("new_generated_game", {"conditions": {}}))
        self.assertTrue(gate.wait_until_started())
        self.assertEqual(self.send("cancel_game_start", {"target_request_id": "start"}, "cancel")["status"], "ok")
        self.assertTrue(self.events.empty())
        gate.release()
        self.assertEqual(self.terminal()["payload"]["code"], "cancelled")
        self.assertEqual(fake.call_count, 1)
        self.assertTrue(self.trial.stopped)

    def test_reviewer_error_stops_before_next_reviewer(self):
        from tests.fakes.scripted_response import ScriptedResponse
        from tests.unit.test_generated_scenario_validation import _fixture
        fake = FakeLLM({GEN: [_success(_fixture().decode())], REVIEW: [ScriptedResponse(ResultStatus.TIMEOUT)]})
        self.setup_controller(fake)
        self.assertIsNone(self.send("new_generated_game", {"conditions": {}}))
        self.assertEqual(self.terminal()["payload"]["code"], "cancelled")
        self.assertEqual([call.role for call in fake.calls], [GEN, REVIEW])
        last = json.loads(self.log.getvalue().splitlines()[-1])
        self.assertEqual((last["stage"], last["reviewer"], last["action"]), ("semantic", "provider_error", "stop"))
        self.assertEqual(self.send("new_generated_game", {"conditions": {}}, "next")["payload"]["code"], "cancelled")

    def test_exhausted_quality_retries_do_not_start_fixed_case(self):
        fake = FakeLLM({GEN: [_success("{")] * 4})
        self.setup_controller(fake)
        self.assertIsNone(self.send("new_generated_game", {"conditions": {}}))
        self.assertEqual(self.terminal()["payload"]["code"], "cancelled")
        self.assertEqual(fake.call_count, 4)
        self.assertTrue(self.trial.stopped)
        rows = [json.loads(line) for line in self.log.getvalue().splitlines()]
        self.assertEqual(rows[-2]["action"], "exhausted")
        self.assertEqual(rows[-1]["reason"], "generation_exhausted")
        self.assertTrue(self.events.empty())

    def test_p3_cancellation_waits_for_terminal_result(self):
        from dataclasses import replace
        from tests.unit.test_text_conversation import _analysis
        saved = _provider()
        self.store.generate_and_adopt("saved", {}, lambda: nullcontext(saved))
        gate = ResponseGate()
        self.addCleanup(gate.close)
        fake = FakeLLM({INTENT: [replace(_analysis("ask_key_record"), gate=gate)]})
        self.setup_controller(fake, "P3")
        self.assertIsNone(self.send("load_generated_game", {"case_id": "CASE-002"}))
        session = self.terminal()["payload"]
        state = self.send("start_investigation", {}, "investigation", session)["payload"]
        self.assertIsNone(self.send("investigate", {"text": "鍵の記録は？"}, "question", state))
        self.assertTrue(gate.wait_until_started())
        receipt = self.send("cancel_generation", {"target_request_id": "question"}, "cancel", state)
        self.assertEqual(receipt["status"], "ok")
        self.assertIsNone(self.controller.cancelled_response)
        self.assertTrue(self.events.empty())
        gate.release()
        self.assertEqual(self.terminal()["payload"]["code"], "cancelled")
        self.assertEqual(self.controller.manager.get_state(state["session_id"]), state)
        self.assertEqual(self.send("investigate", {"text": "次の質問"}, "next", state)["payload"]["code"], "cancelled")
        self.assertEqual(fake.call_count, 1)

    def test_audio_and_wrong_phase_are_blocked(self):
        fake = _provider()
        self.setup_controller(fake, "P3")
        self.assertEqual(self.send("voice_status", {})["payload"]["stt"]["availability"], "execution_disabled")
        state = dict(session_id="session", state_version=1)
        for command, payload in (("transcribe", {"wav_base64": "AA=="}), ("synthesize", {"turn": 1})):
            self.assertEqual(self.send(command, payload, command, state)["payload"]["code"], "invalid_request")
        self.assertEqual(self.send("new_generated_game", {"conditions": {}})["payload"]["code"], "cancelled")
        self.assertEqual(fake.call_count, 0)
