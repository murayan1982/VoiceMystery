"""Exercise the normal live TTS route against a network-blocked ElevenLabs SDK."""

import base64
from hashlib import sha256
import json
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from bridge import live_tts
from bridge.framework_runtime import FrameworkRuntime
from bridge.voice_audio import MAX_MP3_BYTES

from tests.integration import test_reply_playback_ipc
from tests.integration.test_session_ipc import _DEDUCTION_WORKER, _ROOT, _SessionIPCProcess

_MP3 = b"ID3offline-fixture"

_PARENT = _DEDUCTION_WORKER.rsplit("raise SystemExit", 1)[0] + """
import os
import subprocess
from unittest.mock import patch
from bridge import live_tts
from bridge.config import load_config

root = Path.cwd()
case = sys.argv[2]
values = {
    "VOICEMYSTERY_ALLOW_REAL_API": "0" if case == "disabled" else "1",
    "FRAMEWORK_VOICE_OUTPUT_REAL_TTS": "1",
    "FRAMEWORK_VOICE_OUTPUT_ALLOW_PROVIDER_EXECUTION": "1",
    "ELEVENLABS_API_KEY": "stub-elevenlabs-key",
    "VOICE_MASTER": '[]' if case == "missing" else '[{"id":"fixture-voice"}]',
}
config = load_config(app_root=root, fw_root=root, environ=values)

def open_worker(directory, environment):
    with (root / "spawned").open("a") as marker:
        print("worker", file=marker)
    return subprocess.Popen(
        [sys.executable, "-I", "-B", "-c", sys.argv[3], sys.argv[1], str(root)],
        env=environment, cwd=directory, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )

with patch.object(session_ipc, "load_config", return_value=config), \\
     patch.object(live_tts, "find_spec", return_value=object()), \\
     patch.object(live_tts._FrameworkTTS, "_open_worker", side_effect=open_worker), \\
     patch.object(live_tts, "_TIMEOUT_SECONDS", 3 if case == "timeout" else 20):
    raise SystemExit(session_ipc.main(TextConversation(Provider())))
"""

_CHILD = """
import hashlib
import sys
from pathlib import Path
from time import sleep
from types import ModuleType, SimpleNamespace

sys.path.insert(0, sys.argv[1])
root = Path(sys.argv[2])
mode = (root / "mode").read_text() if (root / "mode").exists() else ""

def offline(event, args):
    if event in ("socket.connect", "socket.getaddrinfo", "socket.sendto"):
        raise AssertionError("Network forbidden")
sys.addaudithook(offline)

def convert(**kwargs):
    assert kwargs["model_id"] == "eleven_turbo_v2_5"
    assert kwargs["voice_id"] == "fixture-voice"
    with (root / "texts").open("a") as calls:
        print(hashlib.sha256(kwargs["text"].encode("utf-8")).hexdigest(), file=calls)
    if mode == "invalid":
        yield b"invalid-audio"
        return
    if mode.isdigit():
        yield b"ID3" + b"x" * (int(mode) - 3)
        return
    yield b"ID3offline-fixture"
    (root / "writing").touch()
    while (root / "hold").exists():
        sleep(0.01)

def client(**kwargs):
    assert kwargs["api_key"] == "stub-elevenlabs-key"
    return SimpleNamespace(text_to_speech=SimpleNamespace(convert=convert))

sdk = ModuleType("elevenlabs.client")
sdk.ElevenLabs = client
sys.modules["elevenlabs"] = ModuleType("elevenlabs")
sys.modules["elevenlabs.client"] = sdk
from bridge import live_tts
render = live_tts._render

if mode in ("format", "read", "false", "exception"):
    from dataclasses import replace
    from unittest.mock import patch

    fw = live_tts.FrameworkRuntime().load_framework_for_audio_output()
    session = fw.VoiceOutputSession
    delete = session.delete_artifact

    def checked_delete(self, ref):
        (root / "attempted").touch()
        if mode == "false":
            return False
        if mode == "exception":
            raise OSError("fixture delete")
        return delete(self, ref)

    patch.object(session, "delete_artifact", checked_delete).start()
    if mode == "format":
        speak = session.speak

        def wrong_format(self, request):
            return replace(speak(self, request), audio_format="wav")

        patch.object(session, "speak", wrong_format).start()
    elif mode == "read":
        from contextlib import contextmanager
        open_artifact = session.open_artifact

        @contextmanager
        def failed_read(self, ref):
            with open_artifact(self, ref):
                def read(limit):
                    assert limit == live_tts.MAX_MP3_BYTES + 1
                    (root / "read_failed").touch()
                    raise OSError("fixture read")
                yield SimpleNamespace(read=read)

        patch.object(session, "open_artifact", failed_read).start()

def check_cleanup(text):
    try:
        payload = render(text)
    finally:
        if mode not in ("false", "exception"):
            assert not list(Path.cwd().glob("*.mp3"))
            (root / "clean").touch()
    with (root / "deleted").open("a") as result:
        print("deleted", file=result)
    return payload
live_tts._render = check_cleanup
raise SystemExit(live_tts._main())
"""


class FrameworkPinTests(unittest.TestCase):
    def test_legacy_pins_rejected_individually(self):
        legacy = {
            "framework/audio/_provider_adapter.py": "6020b345dee42eac59925da03d0900a25b7de8e371b98211f3ea21ed25f9e63a",
            "framework/audio/voice_output.py": "df0db6ea33cdc99f4684228c1545b1d6f2345b5c4666d8759e4757cf82afae44",
        }
        runtime = FrameworkRuntime()
        self.assertTrue(live_tts._pinned_framework(runtime))
        with TemporaryDirectory() as directory:
            fixture = FrameworkRuntime(fw_root=directory)
            for path in legacy:
                target = fixture.fw_root / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes((runtime.fw_root / path).read_bytes())
            self.assertTrue(live_tts._pinned_framework(fixture))
            for path, digest in legacy.items():
                with self.subTest(path=path), patch.dict(live_tts._PINNED_FILES, {path: digest}):
                    self.assertFalse(live_tts._pinned_framework(fixture))


class LiveTTSIPCTests(_SessionIPCProcess):
    _start = test_reply_playback_ipc.ReplyPlaybackIPCTests._start
    _at = test_reply_playback_ipc.ReplyPlaybackIPCTests._at
    _turn = test_reply_playback_ipc.ReplyPlaybackIPCTests._turn
    _speech = test_reply_playback_ipc.ReplyPlaybackIPCTests._speech
    _history = test_reply_playback_ipc.ReplyPlaybackIPCTests._history

    def _spawn(self, environment):
        case = self._testMethodName.rsplit("_", 1)[-1]
        self.worker = ["-c", _PARENT, str(_ROOT), case, _CHILD]
        super()._spawn(environment)

    def _wait(self, predicate):
        deadline = monotonic() + 4
        while not predicate() and monotonic() < deadline:
            sleep(0.01)
        self.assertTrue(predicate())

    def _dirs(self):
        return list(self.worker_directory.glob("voice-mystery-tts-*"))

    def _state_matches(self, state, history):
        self.assertEqual(self._game("get_state", session_id=state["session_id"]), state)
        self.assertEqual(self._history(state), history)

    def _assert_success(self, state, turn):
        response = self._send(self._speech(state, turn))
        self.assertEqual(response["status"], "ok")
        self.assertEqual(response["state_version"], state["state_version"])
        self.assertEqual(response["payload"], {"turn": turn, "mp3_base64": base64.b64encode(_MP3).decode()})

    def _start_held(self):
        state = self._turn(self._start())["state"]
        hold = self.worker_directory / "hold"
        hold.touch()
        self.addCleanup(hold.unlink, missing_ok=True)
        request = self._speech(state, 1)
        self._write(json.dumps(request).encode())
        self._wait((self.worker_directory / "writing").exists)
        self.assertEqual(len(list(self.worker_directory.glob("voice-mystery-tts-*/*.mp3"))), 1)
        return state, hold, request

    def test_latest_and_history_turns_use_only_confirmed_reply(self):
        status = self._send(self._request("voice_status"))["payload"]
        self.assertEqual(status["tts"]["availability"], "available")
        self.assertEqual(status["stt"]["availability"], "not_configured")
        first = self._turn(self._start())
        second = self._turn(first["state"], "ask_sale")
        state = second["state"]
        history = self._history(state)
        self.assertNotEqual(first["reply_text"], second["reply_text"])
        stale = dict(state, state_version=state["state_version"] - 1)
        old = dict(state, session_id="retired-session")
        for snapshot, turn, code in (
            (stale, 1, "state_conflict"), (old, 1, "session_mismatch"), (state, 3, "state_conflict"),
        ):
            request = self._speech(snapshot, turn)
            self._assert_error(self._send(request), code, request["request_id"])
        self.assertFalse((self.worker_directory / "spawned").exists())
        for turn in (2, 1):
            self._assert_success(state, turn)
        logged = (self.worker_directory / "texts").read_text().splitlines()
        self.assertEqual(logged, [sha256(x["reply_text"].encode()).hexdigest() for x in (second, first)])
        self.assertEqual((self.worker_directory / "deleted").read_text().splitlines(), ["deleted"] * 2)
        self.assertFalse(self._dirs())
        self._state_matches(state, history)

    def test_mp3_size_boundary(self):
        self.assertEqual(MAX_MP3_BYTES, 964096)
        state = self._turn(self._start())["state"]
        history = self._history(state)
        for size in (MAX_MP3_BYTES - 1, MAX_MP3_BYTES, MAX_MP3_BYTES + 1):
            with self.subTest(size=size):
                (self.worker_directory / "mode").write_text(str(size))
                clean = self.worker_directory / "clean"
                clean.unlink(missing_ok=True)
                request = self._speech(state, 1)
                response = self._send(request)
                if size > MAX_MP3_BYTES:
                    self._assert_error(response, "tts_failed", request["request_id"])
                else:
                    self.assertEqual(response["status"], "ok")
                    audio = base64.b64decode(response["payload"]["mp3_base64"], validate=True)
                    self.assertEqual(audio, b"ID3" + b"x" * (size - 3))
                self.assertTrue(clean.exists())
                self.assertFalse(self._dirs())
                self._state_matches(state, history)

    def test_artifact_failures_preserve_state(self):
        state = self._turn(self._start())["state"]
        history = self._history(state)
        for mode in ("invalid", "format", "read", "false", "exception"):
            with self.subTest(mode=mode):
                (self.worker_directory / "mode").write_text(mode)
                attempted = self.worker_directory / "attempted"
                attempted.unlink(missing_ok=True)
                clean = self.worker_directory / "clean"
                clean.unlink(missing_ok=True)
                request = self._speech(state, 1)
                self._assert_error(self._send(request), "tts_failed", request["request_id"])
                self.assertEqual(attempted.exists(), mode != "invalid")
                if mode == "read":
                    self.assertTrue((self.worker_directory / "read_failed").exists())
                self.assertEqual(clean.exists(), mode in ("invalid", "format", "read"))
                self.assertFalse(self._dirs())
                self._state_matches(state, history)

    def test_no_provider_when_disabled(self):
        self._assert_guard("execution_disabled")

    def test_no_provider_when_missing(self):
        self._assert_guard("not_configured")

    def _assert_guard(self, availability):
        status = self._send(self._request("voice_status"))["payload"]
        self.assertEqual(status["tts"]["availability"], availability)
        state = self._turn(self._start())["state"]
        req = self._speech(state, 1)
        self._assert_error(self._send(req), "tts_unavailable", req["request_id"])
        self.assertFalse((self.worker_directory / "spawned").exists())
        self.assertFalse(self._dirs())

    def test_cancel_late_result_and_remove_artifact(self):
        state, hold, request = self._start_held()
        history = self._history(state)
        cancel = self._at("cancel_generation", state, {"target_request_id": request["request_id"]})
        self.assertEqual(self._send(cancel)["status"], "ok")
        self._assert_error(self._receive()[0], "cancelled", request["request_id"])
        hold.unlink()
        self._wait(lambda: not self._dirs())
        self.assertEqual((self.worker_directory / "deleted").read_text().splitlines(), ["deleted"])
        self._state_matches(state, history)
        self._assert_success(state, 1)

    def test_remove_artifact_after_timeout(self):
        state, _, request = self._start_held()
        history = self._history(state)
        self._assert_error(self._receive()[0], "tts_timeout", request["request_id"])
        self.assertFalse(self._dirs())
        self._state_matches(state, history)

    def test_remove_artifact_on_shutdown_after_cancel(self):
        state, _, request = self._start_held()
        cancel = self._at("cancel_generation", state, {"target_request_id": request["request_id"]})
        self.assertEqual(self._send(cancel)["status"], "ok")
        self._assert_error(self._receive()[0], "cancelled", request["request_id"])
        self.assertEqual(self._send(self._request("shutdown"))["status"], "ok")
        self.assertEqual(self.child.wait(timeout=4), 0)
        self.assertFalse(self._dirs())
        self.assertFalse((self.worker_directory / "deleted").exists())
