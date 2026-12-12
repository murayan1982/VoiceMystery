"""Exercise bounded WAV transcription through the session IPC with a Fake STT."""

import base64
import json
from time import monotonic, sleep

from tests.integration.test_session_ipc import _ROOT, _SessionIPCProcess
from tests.unit.test_voice_processing import _wav

_WORKER = """
import sys
from pathlib import Path
from time import monotonic, sleep
sys.path.insert(0, sys.argv[1])
from bridge import session_ipc
from bridge.provider_contract import ResultStatus
from bridge.voice_audio import RecordingStore, validate_recording
from bridge.voice_processing import VoiceProcessor
from tests.fakes.fake_stt import FakeSTT
from tests.fakes.fake_tts import FakeTTS
from tests.fakes.scripted_response import ScriptedResponse

store = RecordingStore(temp_root=Path.cwd())
class Provider:
    def transcribe(self, request):
        path = store.path_for(request.audio_ref)
        frames = validate_recording(path.read_bytes())
        with Path("audio_calls").open("a") as calls:
            print(frames, file=calls)
        deadline = monotonic() + 5
        while Path("hold_audio").exists() and monotonic() < deadline:
            sleep(0.01)
        result = Path("stt_result").read_text() if Path("stt_result").exists() else "success"
        status, value = {
            "success": (ResultStatus.SUCCESS, "日本語の文字起こし"),
            "empty": (ResultStatus.SUCCESS, "   "),
            "oversize": (ResultStatus.SUCCESS, "あ" * 1001),
            "invalid": (ResultStatus.SUCCESS, "invalid\\x00text"),
            "error": (ResultStatus.PROVIDER_ERROR, None),
            "timeout": (ResultStatus.TIMEOUT, None),
        }[result]
        return FakeSTT([ScriptedResponse(status, value)]).transcribe(request)

raise SystemExit(session_ipc.main(voice=VoiceProcessor(Provider(), FakeTTS([]), recordings=store)))
"""


class VoiceSessionIPCTests(_SessionIPCProcess):
    worker = ["-c", _WORKER, str(_ROOT)]

    def _start(self):
        briefing = self._game("new_game")
        return self._game("start_investigation", session_id=briefing["session_id"], expected_state_version=0)

    def _at(self, command, state, payload):
        return self._request(command, session_id=state["session_id"],
                             expected_state_version=state["state_version"], payload=payload)

    def _audio(self, state, frames=4800):
        return self._at("transcribe", state, {"wav_base64": base64.b64encode(_wav(frames)).decode()})

    def _assert_state(self, state):
        self.assertEqual(self._game("get_state", session_id=state["session_id"]), state)
        history = self._send(self._at("get_history", state, {"before_turn": None}))
        self.assertEqual(history["payload"]["entries"], [])

    def _wait_until(self, condition):
        deadline = monotonic() + 3
        while not condition() and monotonic() < deadline:
            sleep(0.01)
        self.assertTrue(condition())

    def test_japanese_transcript_and_maximum_wav_leave_game_state_unchanged(self):
        state = self._start()
        for frames in (4800, 480000):
            request = self._audio(state, frames)
            result = self._send(request)
            self.assertEqual(result, {"protocol_version": 1, "request_id": request["request_id"],
                                      "session_id": state["session_id"], "state_version": 1,
                                      "status": "ok", "payload": {"transcript": "日本語の文字起こし"}})
        self._assert_state(state)
        self.assertFalse(list(self.worker_directory.glob("voice-mystery-*")))

    def test_invalid_audio_and_arbitrary_paths_fail_before_provider(self):
        state = self._start()
        for payload, code in (
            ({"path": "C:/private.wav"}, "invalid_request"),
            ({"wav_base64": "invalid!"}, "invalid_audio"),
            ({"wav_base64": base64.b64encode(_wav(3, rate=8000)).decode()}, "invalid_audio"),
            ({"wav_base64": base64.b64encode(_wav(480001)).decode()}, "invalid_audio"),
            ({"wav_base64": "A" * 1_286_000}, "invalid_request"),
        ):
            request = self._at("transcribe", state, payload)
            self._assert_error(self._send(request), code, request["request_id"])
        oversized = self._at("transcribe", state, {"wav_base64": "A" * 1_300_000})
        self._assert_error(self._send(oversized), "invalid_request")
        self.assertFalse((self.worker_directory / "audio_calls").exists())
        self._assert_state(state)

    def test_empty_failure_and_timeout_cleanup_allow_retry(self):
        state = self._start()
        for outcome, code in (("empty", "stt_failed"), ("oversize", "stt_failed"), ("invalid", "stt_failed"),
                              ("error", "stt_failed"), ("timeout", "stt_timeout")):
            (self.worker_directory / "stt_result").write_text(outcome)
            request = self._audio(state)
            self._assert_error(self._send(request), code, request["request_id"])
            self._assert_state(state)
            self.assertFalse(list(self.worker_directory.glob("voice-mystery-*")))
        (self.worker_directory / "stt_result").unlink()
        self.assertEqual(self._send(self._audio(state))["status"], "ok")

    def test_duplicate_and_cancelled_or_old_session_results_do_not_apply(self):
        for end_session in (False, True):
            state = self._start()
            hold = self.worker_directory / "hold_audio"
            calls = self.worker_directory / "audio_calls"
            hold.touch()
            calls.unlink(missing_ok=True)
            pending = self._audio(state)
            self._write(json.dumps(pending).encode())
            self._wait_until(calls.exists)
            duplicate = self._audio(state)
            self._assert_error(self._send(duplicate), "proposal_pending", duplicate["request_id"])
            if end_session:
                state = self._start_after_pending(pending)
            else:
                cancel = self._at("cancel_generation", state, {"target_request_id": pending["request_id"]})
                self.assertEqual(self._send(cancel)["status"], "ok")
                self._assert_error(self._receive()[0], "cancelled", pending["request_id"])
            hold.unlink()
            self._wait_until(lambda: not list(self.worker_directory.glob("voice-mystery-*")))
            self._assert_state(state)
            self.assertEqual(len(calls.read_text().splitlines()), 1)
            self.assertEqual(self._send(self._audio(state))["status"], "ok")

    def _start_after_pending(self, pending):
        briefing = self._game("new_game")
        self._assert_error(self._receive()[0], "cancelled", pending["request_id"])
        return self._game("start_investigation", session_id=briefing["session_id"], expected_state_version=0)


class DefaultVoiceSessionIPCTests(_SessionIPCProcess):
    def test_default_session_reports_stt_unavailable_without_changing_the_game(self):
        briefing = self._game("new_game")
        sid = briefing["session_id"]
        state = self._game("start_investigation", session_id=sid, expected_state_version=0)
        request = self._request("transcribe", session_id=sid, expected_state_version=1,
                                payload={"wav_base64": base64.b64encode(_wav()).decode()})
        self._assert_error(self._send(request), "stt_unavailable", request["request_id"])
        self.assertEqual(self._game("get_state", session_id=sid), state)
