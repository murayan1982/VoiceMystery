"""Exercise confirmed-turn speech with Fake TTS and a trusted in-memory fixture."""

import base64
from io import BytesIO
import json
from math import sin, tau
import struct
from time import monotonic, sleep
from uuid import uuid4
import wave

from bridge.voice_audio import validate_recording
from tests.integration.test_session_ipc import _DEDUCTION_WORKER, _ROOT, _SessionIPCProcess


def tone_wav():
    target = BytesIO()
    samples = b"".join(struct.pack("<h", int(3000 * sin(tau * 440 * i / 16000))) for i in range(48000))
    with wave.open(target, "wb") as writer:
        writer.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        writer.writeframes(samples)
    return target.getvalue()


_SPEECH_WORKER = _DEDUCTION_WORKER.rsplit("raise SystemExit", 1)[0] + """
from time import monotonic, sleep
from bridge.config import load_config
from bridge.provider_contract import AudioArtifactRef, FakeAudioRef
from bridge.voice_processing import VoiceProcessor
from tests.fakes.fake_stt import FakeSTT
from tests.fakes.fake_tts import FakeTTS
from tests.fakes.scripted_response import ScriptedResponse
from tests.integration.test_reply_playback_ipc import tone_wav

class SpeechProvider:
    def synthesize(self, request):
        with Path("speech_calls").open("a", encoding="utf-8") as calls:
            print(json.dumps(request.text, ensure_ascii=False), file=calls)
        deadline = monotonic() + 5
        while Path("hold_speech").exists() and monotonic() < deadline:
            sleep(0.01)
        mode = Path("speech_result").read_text() if Path("speech_result").exists() else "ok"
        if mode == "artifact":
            return ProviderResult(request.request_id, ResultStatus.SUCCESS, AudioArtifactRef("opaque-123"))
        status = {"ok": ResultStatus.SUCCESS, "timeout": ResultStatus.TIMEOUT,
                  "error": ResultStatus.PROVIDER_ERROR}[mode]
        ref = FakeAudioRef("test-tone") if status is ResultStatus.SUCCESS else None
        return FakeTTS([ScriptedResponse(status, ref)]).synthesize(request)

def resolve_test_audio(ref):
    if ref != FakeAudioRef("test-tone"):
        raise ValueError
    return tone_wav()

session_ipc.load_config = lambda: load_config(app_root=Path.cwd(), fw_root=Path.cwd(), environ={})
voice = VoiceProcessor(FakeSTT([ScriptedResponse(ResultStatus.SUCCESS, "質問の下書き")]), SpeechProvider())
raise SystemExit(session_ipc.main(TextConversation(Provider()), voice=voice, resolve_test_audio=resolve_test_audio))
"""


class ReplyPlaybackIPCTests(_SessionIPCProcess):
    worker = ["-c", _SPEECH_WORKER, str(_ROOT)]

    def _start(self):
        briefing = self._game("new_game")
        return self._game("start_investigation", session_id=briefing["session_id"], expected_state_version=0)

    def _at(self, command, state, payload):
        return self._request(command, session_id=state["session_id"],
                             expected_state_version=state["state_version"], payload=payload)

    def _turn(self, state, text="ask_key"):
        return self._investigate(self._at("investigate", state, {"text": text}))["payload"]

    def _speech(self, state, turn=None):
        return self._at("synthesize", state, {"turn": state["turn_count"] if turn is None else turn})

    def _history(self, state):
        return self._send(self._at("get_history", state, {"before_turn": None}))["payload"]["entries"]

    def _error(self, request, code):
        self._assert_error(self._send(request), code, request["request_id"])

    def test_voice_status_reports_test_availability_without_opening_a_game(self):
        request = self._request("voice_status")
        response = self._send(request)
        self.assertEqual((response["status"], response["session_id"], response["state_version"]), ("ok", None, None))
        self.assertEqual(set(response["payload"]), {"stt", "tts"})
        for status in response["payload"].values():
            self.assertEqual(set(status), {"provider", "settings", "availability"})
            self.assertEqual(status["availability"], "test_available")
        self._error(self._request("voice_status", payload={"key": "arbitrary"}), "invalid_request")
        self.assertFalse((self.worker_directory / "speech_calls").exists())

    def test_confirmed_turns_use_their_own_reply_and_state_does_not_change(self):
        initial = self._start()
        self._error(self._at("synthesize", initial, {"turn": 1}), "state_conflict")
        first = self._turn(initial)
        second = self._turn(first["state"], "ask_sale")
        state = second["state"]
        history = self._history(state)
        calls = self.worker_directory / "speech_calls"
        self.assertFalse(calls.exists(), "New replies must not trigger speech")
        for payload in ({"turn": 2, "text": "arbitrary"}, {"turn": 2, "path": "C:/test.wav"},
                        {"turn": 2, "url": "https://example.invalid"}, {"turn": True}):
            self._error(self._at("synthesize", state, payload), "invalid_request")
        self._error(self._speech(state, 3), "state_conflict")
        self._error(self._speech(first["state"]), "state_conflict")
        past = self._send(self._speech(state, 1))
        self.assertEqual((past["status"], past["payload"]["turn"]), ("ok", 1))
        self.assertNotEqual(first["reply_text"], second["reply_text"])
        response = self._send(self._speech(state))
        self.assertEqual((response["status"], response["session_id"], response["state_version"]),
                         ("ok", state["session_id"], state["state_version"]))
        self.assertEqual(response["payload"]["turn"], state["turn_count"])
        self.assertEqual(validate_recording(base64.b64decode(response["payload"]["wav_base64"])), 48000)
        self.assertEqual([json.loads(line) for line in calls.read_text(encoding="utf-8").splitlines()],
                         [first["reply_text"], second["reply_text"]])
        self.assertEqual(self._history(state), history)
        self.assertEqual(self._game("get_state", session_id=state["session_id"]), state)

    def test_older_page_reply_can_be_spoken_and_cancelled_without_changing_history(self):
        first = self._turn(self._start())
        state = first["state"]
        for _ in range(20):
            state = self._turn(state, "ask_sale")["state"]
        recent = self._send(self._at("get_history", state, {"before_turn": None}))["payload"]
        self.assertEqual(recent["entries"][0]["turn"], 2)
        paging = self._at("get_history", state, {"before_turn": recent["next_before_turn"]})
        older = self._send(paging)["payload"]
        entry, = older["entries"]
        self.assertEqual((entry["turn"], entry["reply"]), (1, first["reply_text"]))
        self.assertNotEqual(entry["reply"], recent["entries"][-1]["reply"])

        request = self._speech(state, entry["turn"])
        hold = self._hold(request, 1)
        stop = self._at("cancel_generation", state, {"target_request_id": request["request_id"]})
        self.assertEqual(self._send(stop)["status"], "ok")
        self._assert_error(self._receive()[0], "cancelled", request["request_id"])
        hold.unlink()

        response = self._send(self._speech(state, entry["turn"]))
        self.assertEqual((response["status"], response["payload"]["turn"]), ("ok", 1))
        log = self.worker_directory / "speech_calls"
        self.assertEqual([json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()],
                         [entry["reply"], entry["reply"]])
        paging["request_id"] = str(uuid4())
        self.assertEqual(self._send(paging)["payload"], older)
        self.assertEqual(self._history(state), recent["entries"])
        self.assertEqual(self._game("get_state", session_id=state["session_id"]), state)

    def test_failure_timeout_and_opaque_artifact_allow_retry(self):
        reply = self._turn(self._start())
        state = reply["state"]
        marker = self.worker_directory / "speech_result"
        for mode, code in (("error", "tts_failed"), ("timeout", "tts_timeout"), ("artifact", "tts_unavailable")):
            marker.write_text(mode)
            self._error(self._speech(state), code)
            self.assertEqual(self._history(state)[-1]["reply"], reply["reply_text"])
            self.assertEqual(self._game("get_state", session_id=state["session_id"]), state)
        marker.unlink()
        self.assertEqual(self._send(self._speech(state))["status"], "ok")

    def test_stop_wins_before_completion_and_completion_can_win_first(self):
        state = self._turn(self._start())["state"]
        request = self._speech(state)
        hold = self._hold(request, 1)
        stop = self._at("cancel_generation", state, {"target_request_id": request["request_id"]})
        self.assertEqual(self._send(stop)["status"], "ok")
        self._assert_error(self._receive()[0], "cancelled", request["request_id"])
        hold.unlink()
        retry = self._speech(state)
        response = self._send(retry)
        self.assertEqual((response["request_id"], response["status"]), (retry["request_id"], "ok"))
        late_stop = dict(stop, request_id=str(uuid4()), payload={"target_request_id": retry["request_id"]})
        self._error(late_stop, "proposal_mismatch")
        self.assertEqual(self._game("get_state", session_id=state["session_id"]), state)
        self.assertEqual(len(self._history(state)), 1)

    def test_new_question_and_new_session_retire_inflight_speech(self):
        state = self._turn(self._start())["state"]
        pending = self._speech(state)
        hold = self._hold(pending, 1)
        question = self._at("investigate", state, {"text": "ask_sale"})
        self._write(json.dumps(question).encode())
        self._assert_error(self._receive()[0], "cancelled", pending["request_id"])
        proposal = self._receive()[0]
        self.assertEqual((proposal["request_id"], proposal["status"]), (question["request_id"], "proposed"))
        self._send(self._at("cancel_turn", state, proposal["payload"]))
        hold.unlink()

        pending = self._speech(state)
        hold = self._hold(pending, 2)
        replacement = self._game("new_game")
        self._assert_error(self._receive()[0], "cancelled", pending["request_id"])
        hold.unlink()
        self._error(self._speech(state), "session_mismatch")
        self.assertEqual(self._game("get_state", session_id=replacement["session_id"]), replacement)

    def _hold(self, request, calls):
        marker = self.worker_directory / "hold_speech"
        marker.touch()
        self._write(json.dumps(request).encode())
        call_log = self.worker_directory / "speech_calls"
        deadline = monotonic() + 3
        while monotonic() < deadline:
            if call_log.exists() and len(call_log.read_text(encoding="utf-8").splitlines()) == calls:
                return marker
            sleep(0.01)
        self.fail("Fake TTS did not receive the request")
