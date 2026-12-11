"""Provider contract checks FAKE-01 through FAKE-25."""

import builtins
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
import runpy
import tempfile
import threading
import unittest
from unittest.mock import patch

from bridge import provider_contract
from bridge.config import load_config
from bridge.provider_contract import (
    AudioArtifactRef,
    FakeAudioRef,
    LLMRequest,
    LLMRole,
    ProviderResult,
    ResultStatus,
    STTRequest,
    TTSRequest,
)
from tests.fakes import fake_llm, fake_stt, fake_tts, scripted_response
from tests.fakes.fake_llm import FakeLLM
from tests.fakes.fake_stt import FakeSTT
from tests.fakes.fake_tts import FakeTTS
from tests.fakes.scripted_response import (
    ResponseGate,
    ScriptedResponse,
    ScriptedResponseError,
)


_ROLE = LLMRole.INTENT_ANALYZER
_NON_SUCCESS = (
    ResultStatus.PROVIDER_ERROR,
    ResultStatus.TIMEOUT,
    ResultStatus.CANCELLED,
)


class FakeProviderTests(unittest.TestCase):
    def setUp(self):
        for target in (
            "socket.socket.connect",
            "socket.socket.connect_ex",
            "socket.socket.sendto",
            "socket.create_connection",
            "socket.getaddrinfo",
        ):
            network = self.enterContext(
                patch(target, side_effect=AssertionError("Network access during Fake test"))
            )
            self.addCleanup(network.assert_not_called)

    def assert_outcome(self, result, request_id, status, value=None):
        self.assertEqual(result.request_id, request_id)
        self.assertIs(result.status, status)
        self.assertEqual(result.value, value)

    def test_fake_01_llm_success(self):
        raw = '{"intent_ids":["fixture"]}'
        fake = FakeLLM({_ROLE: [ScriptedResponse(ResultStatus.SUCCESS, raw)]})
        result = fake.generate(LLMRequest("text-1", _ROLE, "synthetic prompt"))
        self.assert_outcome(result, "text-1", ResultStatus.SUCCESS, raw)

    def test_fake_02_five_distinct_roles(self):
        expected = {
            "intent_analyzer",
            "character_responder",
            "deduction_analyzer",
            "scenario_generator",
            "scenario_reviewer",
        }
        self.assertEqual({role.value for role in LLMRole}, expected)
        fake = FakeLLM({
            role: [ScriptedResponse(ResultStatus.SUCCESS, role.value)] for role in LLMRole
        })
        for role in LLMRole:
            with self.subTest(role=role):
                request = LLMRequest("role-1", role, "synthetic input")
                self.assert_outcome(fake.generate(request), "role-1", ResultStatus.SUCCESS, role.value)

    def test_fake_03_roles_do_not_share_responses(self):
        fake = FakeLLM({_ROLE: [ScriptedResponse(ResultStatus.SUCCESS, "first role")]})
        with self.assertRaises(ScriptedResponseError):
            fake.generate(LLMRequest("other-role", LLMRole.SCENARIO_REVIEWER, "input"))
        result = fake.generate(LLMRequest("intended-role", _ROLE, "input"))
        self.assert_outcome(result, "intended-role", ResultStatus.SUCCESS, "first role")

    def test_fake_04_script_order(self):
        fake = FakeLLM({_ROLE: [
            ScriptedResponse(ResultStatus.SUCCESS, "first"),
            ScriptedResponse(ResultStatus.SUCCESS, "second"),
        ]})
        for position, text in enumerate(("first", "second"), start=1):
            request_id = f"call-{position}"
            result = fake.generate(LLMRequest(request_id, _ROLE, "input"))
            self.assert_outcome(result, request_id, ResultStatus.SUCCESS, text)

    def test_fake_05_unregistered_or_exhausted_raises(self):
        request = LLMRequest("request", _ROLE, "input")
        with self.assertRaisesRegex(ScriptedResponseError, "No scripted response"):
            FakeLLM({}).generate(request)
        fake = FakeLLM({_ROLE: [ScriptedResponse(ResultStatus.SUCCESS, "once")]})
        fake.generate(request)
        with self.assertRaisesRegex(ScriptedResponseError, "No scripted response"):
            fake.generate(request)

    def test_fake_06_empty_text_stays_successful(self):
        fake = FakeLLM({_ROLE: [ScriptedResponse(ResultStatus.SUCCESS, "")]})
        result = fake.generate(LLMRequest("empty", _ROLE, "input"))
        self.assert_outcome(result, "empty", ResultStatus.SUCCESS, "")

    def test_fake_07_invalid_json_is_returned_verbatim(self):
        raw = '  {"broken": \n'
        fake = FakeLLM({_ROLE: [ScriptedResponse(ResultStatus.SUCCESS, raw)]})
        result = fake.generate(LLMRequest("invalid", _ROLE, "input"))
        self.assert_outcome(result, "invalid", ResultStatus.SUCCESS, raw)

    def test_fake_08_provider_error(self):
        fake = FakeLLM({_ROLE: [ScriptedResponse(ResultStatus.PROVIDER_ERROR)]})
        result = fake.generate(LLMRequest("error", _ROLE, "input"))
        self.assert_outcome(result, "error", ResultStatus.PROVIDER_ERROR)

    def test_fake_09_scripted_timeout(self):
        fake = FakeLLM({_ROLE: [ScriptedResponse(ResultStatus.TIMEOUT)]})
        result = fake.generate(LLMRequest("timeout", _ROLE, "input"))
        self.assert_outcome(result, "timeout", ResultStatus.TIMEOUT)

    def test_fake_10_scripted_cancellation(self):
        fake = FakeLLM({_ROLE: [ScriptedResponse(ResultStatus.CANCELLED)]})
        result = fake.generate(LLMRequest("cancel", _ROLE, "input"))
        self.assert_outcome(result, "cancel", ResultStatus.CANCELLED)

    def test_fake_11_hold_and_release(self):
        pool = self.enterContext(ThreadPoolExecutor(max_workers=1))
        gate = ResponseGate()
        self.addCleanup(gate.close)
        fake = FakeLLM({_ROLE: [
            ScriptedResponse(ResultStatus.SUCCESS, "held", gate),
            ScriptedResponse(ResultStatus.SUCCESS, "next"),
        ]})
        held = pool.submit(fake.generate, LLMRequest("held", _ROLE, "input"))
        self.assertTrue(gate.wait_until_started())
        self.assertFalse(held.done())
        next_result = fake.generate(LLMRequest("next", _ROLE, "input"))
        self.assert_outcome(next_result, "next", ResultStatus.SUCCESS, "next")
        gate.release()
        self.assert_outcome(held.result(timeout=5), "held", ResultStatus.SUCCESS, "held")

    def test_fake_12_late_delivery_after_cancellation(self):
        pool = self.enterContext(ThreadPoolExecutor(max_workers=1))
        gate = ResponseGate(deliver_after_cancel=True)
        self.addCleanup(gate.close)
        fake = FakeLLM({_ROLE: [ScriptedResponse(ResultStatus.SUCCESS, "old response", gate)]})
        future = pool.submit(fake.generate, LLMRequest("old-request", _ROLE, "old input"))
        self.assertTrue(gate.wait_until_started())
        gate.cancel()
        self.assertFalse(future.done())
        gate.release()
        self.assert_outcome(future.result(timeout=5), "old-request", ResultStatus.SUCCESS, "old response")

    def test_fake_13_call_count_and_synthetic_inputs(self):
        fake = FakeLLM({_ROLE: [
            ScriptedResponse(ResultStatus.SUCCESS, "a"),
            ScriptedResponse(ResultStatus.SUCCESS, "b"),
        ]})
        requests = (
            LLMRequest("call-1", _ROLE, "first synthetic input"),
            LLMRequest("call-2", _ROLE, "second synthetic input"),
        )
        for request in requests:
            fake.generate(request)
        self.assertEqual(fake.call_count, 2)
        self.assertEqual(fake.calls, requests)
        self.assertEqual(fake.calls[1].prompt, "second synthetic input")

    def test_fake_14_instances_do_not_share_state(self):
        scripts = {_ROLE: [ScriptedResponse(ResultStatus.SUCCESS, "once per instance")]}
        first, second = FakeLLM(scripts), FakeLLM(scripts)
        request = LLMRequest("one", _ROLE, "input")
        first.generate(request)
        self.assertEqual(second.calls, ())
        second.generate(request)
        self.assertEqual(first.call_count, 1)
        self.assertEqual(second.call_count, 1)

        gate = ResponseGate()
        self.addCleanup(gate.close)
        held_script = {_ROLE: [ScriptedResponse(ResultStatus.SUCCESS, "held", gate)]}
        FakeLLM(held_script)
        with self.assertRaisesRegex(ScriptedResponseError, "only be registered once"):
            FakeLLM(held_script)

    def test_fake_15_stt_success(self):
        fake = FakeSTT([ScriptedResponse(ResultStatus.SUCCESS, "synthetic transcript")])
        result = fake.transcribe(STTRequest("audio", "opaque-test-input"))
        self.assert_outcome(result, "audio", ResultStatus.SUCCESS, "synthetic transcript")

    def test_fake_16_stt_empty(self):
        fake = FakeSTT([ScriptedResponse(ResultStatus.SUCCESS, "")])
        result = fake.transcribe(STTRequest("audio", "opaque-test-input"))
        self.assert_outcome(result, "audio", ResultStatus.SUCCESS, "")

    def test_fake_17_stt_non_success_states(self):
        fake = FakeSTT([ScriptedResponse(status) for status in _NON_SUCCESS])
        for status in _NON_SUCCESS:
            with self.subTest(status=status):
                result = fake.transcribe(STTRequest("audio", "opaque-test-input"))
                self.assert_outcome(result, "audio", status)

    def test_fake_18_tts_success_is_test_only(self):
        marker = FakeAudioRef("synthetic-voice")
        fake = FakeTTS([ScriptedResponse(ResultStatus.SUCCESS, marker)])
        result = fake.synthesize(TTSRequest("tts", "synthetic text"))
        self.assert_outcome(result, "tts", ResultStatus.SUCCESS, marker)
        self.assertIsInstance(result.value, FakeAudioRef)

    def test_fake_19_tts_non_success_states(self):
        fake = FakeTTS([ScriptedResponse(status) for status in _NON_SUCCESS])
        for status in _NON_SUCCESS:
            with self.subTest(status=status):
                result = fake.synthesize(TTSRequest("tts", "synthetic text"))
                self.assert_outcome(result, "tts", status)

    def test_fake_20_fake_tts_cannot_supply_playback_artifacts(self):
        fake = FakeTTS([ScriptedResponse(ResultStatus.SUCCESS, FakeAudioRef("test-marker"))])
        result = fake.synthesize(TTSRequest("tts", "synthetic text"))
        self.assertNotIsInstance(result.value, AudioArtifactRef)
        for invalid in ("fixture.wav", AudioArtifactRef("opaque-real-reference")):
            with self.subTest(value_type=type(invalid).__name__):
                fake = FakeTTS([ScriptedResponse(ResultStatus.SUCCESS, invalid)])
                with self.assertRaisesRegex(TypeError, "test-only audio reference"):
                    fake.synthesize(TTSRequest("tts", "synthetic text"))

    def test_fake_21_debug_output_redacts_private_values(self):
        marker = "synthetic-private-marker"
        request = LLMRequest(marker, _ROLE, f"prompt with {marker}")
        response = ScriptedResponse(ResultStatus.SUCCESS, marker)
        fake = FakeLLM({_ROLE: [response]})
        observed = fake.generate(request)
        private_records = (
            fake.calls, request, response, observed, STTRequest(marker, marker),
            TTSRequest(marker, marker), AudioArtifactRef(marker), FakeAudioRef(marker),
        )
        for record in private_records:
            self.assertNotIn(marker, repr(record))
            self.assertNotIn(marker, str(record))
        with self.assertRaises(ScriptedResponseError) as raised:
            fake.generate(request)
        self.assertNotIn(marker, str(raised.exception))
        with self.assertRaises(ValueError) as raised:
            ProviderResult(marker, ResultStatus.PROVIDER_ERROR, marker)
        self.assertNotIn(marker, str(raised.exception))

    def test_fake_22_framework_and_external_sdk_imports_blocked(self):
        original_import = builtins.__import__
        forbidden = {
            "framework", "openai", "google", "genai", "xai_sdk", "elevenlabs",
            "dotenv", "requests", "httpx", "speech_recognition", "pyaudio", "winsound",
        }

        def guarded_import(name, *args, **kwargs):
            if name.partition(".")[0] in forbidden:
                self.fail("Fake provider imported a forbidden module")
            return original_import(name, *args, **kwargs)

        with patch("builtins.__import__", side_effect=guarded_import):
            for module in (provider_contract, scripted_response, fake_llm, fake_stt, fake_tts):
                runpy.run_path(module.__file__)
            llm = FakeLLM({_ROLE: [ScriptedResponse(ResultStatus.SUCCESS, "text")]})
            stt = FakeSTT([ScriptedResponse(ResultStatus.SUCCESS, "transcript")])
            tts = FakeTTS([ScriptedResponse(ResultStatus.SUCCESS, FakeAudioRef("marker"))])
            llm.generate(LLMRequest("llm", _ROLE, "synthetic prompt"))
            stt.transcribe(STTRequest("stt", "opaque-test-input"))
            tts.synthesize(TTSRequest("tts", "synthetic text"))

    def test_fake_23_fakes_do_not_read_or_generate_files(self):
        with ExitStack() as stack:
            for target in ("builtins.open", "io.open", "os.open", "pathlib.Path.open"):
                blocked = stack.enter_context(
                    patch(target, side_effect=AssertionError("Fake performed file I/O"))
                )
                self.addCleanup(blocked.assert_not_called)
            stt = FakeSTT([ScriptedResponse(ResultStatus.SUCCESS, "text")])
            tts = FakeTTS([ScriptedResponse(ResultStatus.SUCCESS, FakeAudioRef("test-only"))])
            self.assertEqual(stt.transcribe(STTRequest("stt", "fixture.wav")).value, "text")
            self.assertIsInstance(tts.synthesize(TTSRequest("tts", "text")).value, FakeAudioRef)

    def test_fake_24_held_worker_closes_and_does_not_survive_teardown(self):
        pool = self.enterContext(ThreadPoolExecutor(max_workers=1))
        gate = ResponseGate(deliver_after_cancel=True)
        self.addCleanup(gate.close)
        fake = FakeSTT([ScriptedResponse(ResultStatus.SUCCESS, "held text", gate)])

        def transcribe():
            thread = threading.current_thread()
            result = fake.transcribe(STTRequest("held", "opaque-test-input"))
            return thread, result

        future = pool.submit(transcribe)
        self.assertTrue(gate.wait_until_started())
        gate.close()
        thread, result = future.result(timeout=5)
        pool.shutdown(wait=True)
        self.assertFalse(thread.is_alive())
        self.assert_outcome(result, "held", ResultStatus.CANCELLED)

    def test_fake_25_available_with_real_api_guard_off(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        config = load_config(
            app_root=root,
            fw_root=root / "absent-fw",
            environ={"VOICEMYSTERY_ALLOW_REAL_API": "0"},
        )
        self.assertFalse(config.allow_real_api)
        fake = FakeLLM({_ROLE: [ScriptedResponse(ResultStatus.SUCCESS, "offline response")]})
        result = fake.generate(LLMRequest("offline", _ROLE, "synthetic input"))
        self.assert_outcome(result, "offline", ResultStatus.SUCCESS, "offline response")

    def test_wait_limit_is_a_script_error_and_not_a_provider_timeout(self):
        gate = ResponseGate(wait_timeout=0.01)
        self.addCleanup(gate.close)
        fake = FakeSTT([ScriptedResponse(ResultStatus.SUCCESS, "never released", gate)])
        with self.assertRaisesRegex(ScriptedResponseError, "test wait limit"):
            fake.transcribe(STTRequest("held", "opaque-test-input"))

    def test_gate_can_cancel_held_delivery_without_producing_late_text(self):
        pool = self.enterContext(ThreadPoolExecutor(max_workers=1))
        gate = ResponseGate()
        self.addCleanup(gate.close)
        fake = FakeSTT([ScriptedResponse(ResultStatus.SUCCESS, "will not be delivered", gate)])
        future = pool.submit(fake.transcribe, STTRequest("held", "opaque-test-input"))
        self.assertTrue(gate.wait_until_started())
        gate.cancel()
        self.assert_outcome(future.result(timeout=5), "held", ResultStatus.CANCELLED)
