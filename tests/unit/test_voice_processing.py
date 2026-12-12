"""Offline checks for WAV handoff, correlated voice results, and guarded FW mocks."""

from io import BytesIO
import os
from pathlib import Path
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
import unittest
from uuid import UUID
import wave

from bridge.framework_runtime import FrameworkRuntime
from bridge.provider_contract import AudioArtifactRef, FakeAudioRef, ProviderResult, ResultStatus
from bridge.voice_audio import MAX_FRAMES, RecordingStore, validate_recording
from bridge.voice_processing import VoiceProcessor
from tests.fakes.fake_stt import FakeSTT
from tests.fakes.fake_tts import FakeTTS
from tests.fakes.scripted_response import ResponseGate, ScriptedResponse


def _wav(frames=3, *, rate=16000, sample_width=2, channels=1):
    target = BytesIO()
    with wave.open(target, "wb") as writer:
        writer.setparams((channels, sample_width, rate, 0, "NONE", "not compressed"))
        writer.writeframes(bytes(frames * channels * sample_width))
    return target.getvalue()


def _riff(*chunks):
    body = b"WAVE" + b"".join(struct.pack("<4sI", name, len(data)) + data + bytes(len(data) % 2)
                                for name, data in chunks)
    return b"RIFF" + struct.pack("<I", len(body)) + body


def _status(status, value=None, gate=None):
    return ScriptedResponse(status, value, gate)


class RecordingTests(unittest.TestCase):
    def test_wav_limits_accept_one_frame_and_thirty_seconds(self):
        for frames in (1, MAX_FRAMES):
            with self.subTest(frames=frames):
                self.assertEqual(validate_recording(_wav(frames)), frames)
        for frames in (0, MAX_FRAMES + 1):
            with self.subTest(frames=frames), self.assertRaises(ValueError):
                validate_recording(_wav(frames))

    def test_wav_rejects_bad_format_and_chunk_boundaries(self):
        valid = _wav()
        pcm = valid[20:36]
        for wav in (
            b"", b"not-a-wave", valid[:-1], valid + b"extra",
            _wav(rate=44100), _wav(sample_width=1), _wav(channels=2),
            _riff((b"fmt ", struct.pack("<H", 3) + pcm[2:]), (b"data", b"12")),
            _riff((b"fmt ", pcm), (b"data", b"123")),
            _riff((b"fmt ", pcm), (b"data", b"12"), (b"data", b"34")),
            _riff((b"data", b"12"), (b"fmt ", pcm)),
        ):
            with self.subTest(header=wav[:44]), self.assertRaises(ValueError):
                validate_recording(wav)

    def test_extensible_pcm_and_padded_metadata_are_accepted(self):
        pcm = _wav()[20:36]
        fmt = (struct.pack("<H", 0xFFFE) + pcm[2:] + struct.pack("<HHI", 22, 16, 4)
               + UUID("00000001-0000-0010-8000-00aa00389b71").bytes_le)
        self.assertEqual(validate_recording(_riff((b"fmt ", fmt), (b"JUNK", b"x"), (b"data", bytes(4)))), 2)

    def test_store_lifetime_and_exception_cleanup(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            store = RecordingStore(temp_root=root)
            with self.assertRaisesRegex(RuntimeError, "fixture failure"):
                with store.stage("fixture-ref", _wav()):
                    path = store.path_for("fixture-ref")
                    self.assertEqual(path.read_bytes(), _wav())
                    self.assertIsNone(store.path_for("wrong-ref"))
                    raise RuntimeError("fixture failure")
            self.assertIsNone(store.path_for("fixture-ref"))
            self.assertEqual(list(root.iterdir()), [])


class VoiceProcessorTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.recordings = RecordingStore(temp_root=self.root)
        self.addCleanup(self.wait_for_cleanup)

    def processor(self, stt=None, tts=None):
        return VoiceProcessor(stt or FakeSTT([]), tts or FakeTTS([]), recordings=self.recordings)

    def gate(self):
        gate = ResponseGate(deliver_after_cancel=True)
        self.addCleanup(gate.close)
        return gate

    def wait_for_cleanup(self):
        deadline = monotonic() + 3
        while any(self.root.iterdir()) and monotonic() < deadline:
            sleep(0.01)
        self.assertEqual(list(self.root.iterdir()), [])

    def assert_outcome(self, operation, status, value=None):
        self.assertEqual(operation.result(), ProviderResult(operation.request_id, status, value))

    def test_fake_outcomes_are_correlated_in_both_directions(self):
        s = ResultStatus
        processor = self.processor(
            FakeSTT([_status(s.SUCCESS, "書斎"), _status(s.PROVIDER_ERROR), _status(s.TIMEOUT), _status(s.CANCELLED)]),
            FakeTTS([_status(s.SUCCESS, FakeAudioRef("sample")), _status(s.PROVIDER_ERROR),
                     _status(s.TIMEOUT), _status(s.CANCELLED)]),
        )
        for action, value in ((lambda: processor.transcribe(_wav()), "書斎"),
                              (lambda: processor.synthesize("確定済みの返答"), FakeAudioRef("sample"))):
            for status in (s.SUCCESS, s.PROVIDER_ERROR, s.TIMEOUT, s.CANCELLED):
                with self.subTest(status=status, value=value):
                    operation = action()
                    self.assert_outcome(operation, status, value if status is s.SUCCESS else None)
                    self.assertTrue(processor.is_current(operation.request_id))
                    self.wait_for_cleanup()

    def test_cancellation_and_replacement_do_not_deliver_old_stt_or_reuse_recording(self):
        gate = self.gate()
        fake = FakeSTT([_status(ResultStatus.SUCCESS, "古い結果", gate),
                        _status(ResultStatus.SUCCESS, "新しい結果")])
        paths = []

        def transcribe(request):
            path = self.recordings.path_for(request.audio_ref)
            paths.append(path)
            self.assertEqual(path.read_bytes(), _wav())
            return fake.transcribe(request)

        processor = self.processor(stt=SimpleNamespace(transcribe=transcribe))
        old = processor.transcribe(_wav())
        self.assertTrue(gate.wait_until_started())
        self.assertTrue(old.cancel())
        self.assert_outcome(old, ResultStatus.CANCELLED)
        current = processor.transcribe(_wav())
        self.assert_outcome(current, ResultStatus.SUCCESS, "新しい結果")
        self.assertFalse(processor.is_current(old.request_id))
        self.assertTrue(processor.is_current(current.request_id))
        self.assertNotEqual(paths[0], paths[1])
        self.assertFalse(paths[1].exists())
        gate.release()
        self.wait_for_cleanup()
        self.assertIsNone(self.recordings.path_for(old.request_id))
        self.assert_outcome(old, ResultStatus.CANCELLED)

    def test_tts_supersession_discards_a_late_success(self):
        gate = self.gate()
        fake = FakeTTS([_status(ResultStatus.SUCCESS, FakeAudioRef("old"), gate),
                        _status(ResultStatus.SUCCESS, FakeAudioRef("new"))])
        returned = Event()

        def synthesize(request):
            result = fake.synthesize(request)
            if request.text == "旧返信":
                returned.set()
            return result

        processor = self.processor(tts=SimpleNamespace(synthesize=synthesize))
        old = processor.synthesize("旧返信")
        self.assertTrue(gate.wait_until_started())
        current = processor.synthesize("新返信")
        self.assert_outcome(old, ResultStatus.CANCELLED)
        self.assert_outcome(current, ResultStatus.SUCCESS, FakeAudioRef("new"))
        self.assertFalse(processor.is_current(old.request_id))
        gate.release()
        self.assertTrue(returned.wait(2))
        self.assert_outcome(old, ResultStatus.CANCELLED)
        self.assert_outcome(current, ResultStatus.SUCCESS, FakeAudioRef("new"))

    def test_deadline_suppresses_late_transcript_and_cleans_after_provider_returns(self):
        gate = self.gate()
        processor = self.processor(stt=FakeSTT([_status(ResultStatus.SUCCESS, "遅延", gate)]))
        operation = processor.transcribe(_wav(), timeout=0.5)
        self.assertTrue(gate.wait_until_started())
        self.assert_outcome(operation, ResultStatus.TIMEOUT)
        gate.release()
        self.wait_for_cleanup()
        self.assert_outcome(operation, ResultStatus.TIMEOUT)

    def test_transcription_and_synthesis_have_independent_current_requests(self):
        gate = self.gate()
        processor = self.processor(
            FakeSTT([_status(ResultStatus.SUCCESS, "文字起こし", gate)]),
            FakeTTS([_status(ResultStatus.SUCCESS, FakeAudioRef("rendered"))]),
        )
        recording = processor.transcribe(_wav())
        self.assertTrue(gate.wait_until_started())
        playback = processor.synthesize("確定済みの返答")
        self.assert_outcome(playback, ResultStatus.SUCCESS, FakeAudioRef("rendered"))
        self.assertTrue(processor.is_current(recording.request_id))
        self.assertTrue(processor.is_current(playback.request_id))
        gate.release()
        self.assert_outcome(recording, ResultStatus.SUCCESS, "文字起こし")

    def test_wrong_id_and_wrong_payload_are_rejected(self):
        wrong_id = SimpleNamespace(transcribe=lambda request: ProviderResult("wrong", ResultStatus.SUCCESS, "古い"))
        wrong_type = SimpleNamespace(synthesize=lambda request: ProviderResult(
            request.request_id, ResultStatus.SUCCESS, AudioArtifactRef("C:/private.mp3"),
        ))
        processor = self.processor(stt=wrong_id, tts=wrong_type)
        self.assert_outcome(processor.transcribe(_wav()), ResultStatus.PROVIDER_ERROR)
        self.assert_outcome(processor.synthesize("返答"), ResultStatus.PROVIDER_ERROR)
        self.wait_for_cleanup()

    def test_real_reference_type_is_preserved_without_accessing_artifact(self):
        ref = AudioArtifactRef("voice_artifact-123")
        tts = SimpleNamespace(synthesize=lambda request: ProviderResult(request.request_id, ResultStatus.SUCCESS, ref))
        self.assert_outcome(self.processor(tts=tts).synthesize("返答"), ResultStatus.SUCCESS, ref)

    def test_invalid_wav_never_reaches_provider_and_provider_exception_cleans_up(self):
        calls = []

        def fail(request):
            calls.append(request.request_id)
            raise ValueError("private failure")

        processor = self.processor(stt=SimpleNamespace(transcribe=fail))
        self.assert_outcome(processor.transcribe(_wav(MAX_FRAMES + 1)), ResultStatus.PROVIDER_ERROR)
        self.assertEqual(calls, [])
        valid = processor.transcribe(_wav())
        self.assert_outcome(valid, ResultStatus.PROVIDER_ERROR)
        self.assertEqual(calls, [valid.request_id])
        self.wait_for_cleanup()


class FrameworkVoiceTests(unittest.TestCase):
    def test_mock_adapters_use_only_guarded_public_apis(self):
        suite_root = Path(__file__).resolve().parents[2]
        worker = """
import os
from pathlib import Path
import sys
from types import SimpleNamespace
sys.path.insert(0, sys.argv[1])
from bridge.framework_runtime import FrameworkRuntime
from bridge.provider_contract import STTRequest, TTSRequest, ResultStatus
from bridge.voice_processing import FrameworkMockVoiceProvider
from scripts.smoke_framework import _OfflineAudit

root = Path(sys.argv[2])
if os.environ['VOICEMYSTERY_ALLOW_REAL_API'] != '0':
    raise RuntimeError('Expected real API disabled')
audit = _OfflineAudit(())
sys.meta_path.insert(0, audit)
sys.addaudithook(audit.audit)
sys.setprofile(audit.profile)
runtime = FrameworkRuntime()
config = SimpleNamespace(input_language_code='ja', output_language_code='ja')
provider = FrameworkMockVoiceProvider(runtime, config, project_root=root)
stt = provider.transcribe(STTRequest('stt-fixture', 'opaque-fixture'))
tts = provider.synthesize(TTSRequest('tts-fixture', 'テスト'))
assert stt.request_id == 'stt-fixture' and stt.status is ResultStatus.SUCCESS and stt.value.strip()
assert tts.request_id == 'tts-fixture' and tts.status is ResultStatus.PROVIDER_ERROR and tts.value is None
assert not any((audit.dotenv_denied, audit.network_attempts, audit.sdk_import_attempts,
                audit.audio_attempts, audit.text_factory_calls, audit.side_effect_attempts))
"""
        with TemporaryDirectory() as directory:
            root = Path(directory)
            config = SimpleNamespace(input_language_code="ja", output_language_code="ja",
                                     app_preset="text_chat", framework_voice_output_provider="elevenlabs")
            environment = FrameworkRuntime().worker_environment(config, temp_root=root, host=os.environ)
            environment["VOICEMYSTERY_ALLOW_REAL_API"] = "0"
            child = subprocess.run(
                [sys.executable, "-I", "-B", "-c", worker, str(suite_root), str(root)],
                cwd=root, env=environment, capture_output=True, timeout=15,
            )
            self.assertEqual(child.returncode, 0, child.stderr.decode("utf-8", errors="replace"))
