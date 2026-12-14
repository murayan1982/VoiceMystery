"""Public FW STT composition exercised without an SDK or a network connection."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from bridge.framework_runtime import FrameworkRuntime, FrameworkRuntimeError
from bridge.live_stt import _recognize


class LiveFrameworkSTTTests(unittest.TestCase):
    def test_public_factory_receives_file_source_and_closes(self):
        factory = Mock()
        factory.return_value.transcribe_audio_result.return_value = SimpleNamespace(
            outcome="completed", is_completed=True, text="synthetic transcription",
        )
        fw = SimpleNamespace(
            create_voice_input_session=factory, VoiceInputAudioSource=Mock(),
            VoiceInputAudioFormat=Mock(), VoiceInputRequest=Mock(),
        )
        with TemporaryDirectory() as directory:
            path = Path(directory) / "capture.wav"
            with (
                patch.dict(os.environ, {"VOICEMYSTERY_ALLOW_REAL_API": "1"}),
                patch.object(FrameworkRuntime, "_load_framework", return_value=fw),
                patch.object(FrameworkRuntime, "verify_loaded_origins") as verify,
            ):
                result = _recognize(path, "synthetic credential", "ja")
        self.assertEqual(result, {"status": "success", "text": "synthetic transcription"})
        options = factory.call_args.kwargs
        self.assertEqual(options["provider"], "openai")
        self.assertEqual(options["private_credential"], "synthetic credential")
        self.assertEqual(options["credential_env"], {})
        for flag in ("real_stt_enabled", "allow_provider_execution", "allow_provider_sdk_import",
                     "allow_provider_client_creation", "allow_real_provider_execution"):
            self.assertIs(options[flag], True)
        fw.VoiceInputAudioFormat.wav.assert_called_once_with(sample_rate_hz=16000, channel_count=1)
        fw.VoiceInputAudioSource.from_file_path.assert_called_once_with(
            str(path), audio_format=fw.VoiceInputAudioFormat.wav.return_value,
            language="ja", max_duration_ms=30_000,
        )
        factory.return_value.close.assert_called_once_with()
        self.assertEqual(verify.call_count, 2)

    def test_worker_denies_execution_before_import(self):
        with (
            patch.dict(os.environ, {"VOICEMYSTERY_ALLOW_REAL_API": "0"}),
            patch.object(FrameworkRuntime, "_load_framework") as load,
        ):
            with self.assertRaisesRegex(FrameworkRuntimeError, "real_api_disabled"):
                _recognize(Path("capture.wav"), "synthetic credential", "ja")
        load.assert_not_called()
