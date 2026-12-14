"""ElevenLabs output through a request-owned, isolated Framework session."""

import ast
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from importlib.util import find_spec
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bridge.audio_worker import AudioWorker
from bridge.config import Configuration
from bridge.framework_runtime import FrameworkRuntime
from bridge.provider_contract import Mp3Audio, ProviderResult, ResultStatus, TTSRequest
from bridge.voice_audio import MAX_MP3_BYTES

# Runtime files introduced by the reviewed FW revision d5f715fcd773.
_PINNED_FILES = {
    "framework/audio/_provider_adapter.py": "6020b345dee42eac59925da03d0900a25b7de8e371b98211f3ea21ed25f9e63a",
    "framework/audio/voice_output.py": "df0db6ea33cdc99f4684228c1545b1d6f2345b5c4666d8759e4757cf82afae44",
}
_TIMEOUT_SECONDS = 35
_MAX_TEXT_BYTES = 5008 * 4


def _literal_settings(path: Path, names: set[str]) -> dict:
    result = {}
    for node in ast.parse(path.read_bytes()).body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in names:
                    result[target.id] = ast.literal_eval(node.value)
    return result


def tts_configured(config: Configuration) -> bool:
    """Check the selected FW voice and model without importing provider modules."""
    if (config.framework_voice_output_provider.strip().lower() != "elevenlabs"
            or not config.get_secret("ELEVENLABS_API_KEY").strip()):
        return False
    fw_root = FrameworkRuntime().fw_root
    try:
        voices = json.loads(config.get_secret("VOICE_MASTER"))
        if not isinstance(voices, list):
            return False
        indexes = _literal_settings(
            fw_root / "config" / "defaults.py", {"SELECT_VOICE_INDEX", "SELECT_TTS_MODEL_INDEX"},
        )
        models = _literal_settings(fw_root / "registry" / "tts.py", {"TTS_MODEL_MASTER"})["TTS_MODEL_MASTER"]
        voice_index = indexes["SELECT_VOICE_INDEX"]
        model_index = indexes["SELECT_TTS_MODEL_INDEX"]
        if (type(voice_index) is not int or type(model_index) is not int
                or not 0 <= voice_index < len(voices) or not 0 <= model_index < len(models)):
            return False
        voice = voices[voice_index]
        return isinstance(voice, dict) and bool(str(voice.get("id") or "").strip()) and bool(models[model_index])
    except (OSError, ValueError, SyntaxError, RecursionError, KeyError, TypeError):
        return False


def _pinned_framework(runtime: FrameworkRuntime) -> bool:
    try:
        return all(
            sha256((runtime.fw_root / path).read_bytes().replace(b"\r\n", b"\n")).hexdigest() == expected
            for path, expected in _PINNED_FILES.items()
        )
    except OSError:
        return False


def configured_tts(config: Configuration) -> "_FrameworkTTS | None":
    if not config.allow_real_tts or not tts_configured(config):
        return None
    runtime = FrameworkRuntime()
    if not _pinned_framework(runtime) or find_spec("elevenlabs") is None:
        return None
    return _FrameworkTTS(config, runtime)


class _FrameworkTTS(AudioWorker):
    def __init__(self, config: Configuration, runtime: FrameworkRuntime) -> None:
        super().__init__()
        self._config = config
        self._runtime = runtime

    @staticmethod
    def _open_worker(directory: Path, environment: dict[str, str]) -> subprocess.Popen:
        return subprocess.Popen(
            [sys.executable, "-I", "-B", str(Path(__file__).resolve())],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            cwd=directory, env=environment,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    def synthesize(self, request: TTSRequest) -> ProviderResult[Mp3Audio]:
        failure = ProviderResult(request.request_id, ResultStatus.PROVIDER_ERROR)
        if not self._config.allow_real_tts:
            return failure
        try:
            with TemporaryDirectory(prefix="voice-mystery-tts-") as location:
                directory = Path(location)
                environment = self._runtime.worker_environment(self._config, temp_root=directory, host=os.environ)
                environment.update(
                    VOICEMYSTERY_ALLOW_REAL_API="1",
                    VOICEMYSTERY_TTS_WORKER="1",
                    FRAMEWORK_VOICE_OUTPUT_PROVIDER="elevenlabs",
                    ELEVENLABS_API_KEY=self._config.get_secret("ELEVENLABS_API_KEY"),
                    VOICE_MASTER=self._config.get_secret("VOICE_MASTER"),
                )
                process = self.run(
                    lambda: self._open_worker(directory, environment),
                    request.text.encode("utf-8"), timeout=_TIMEOUT_SECONDS,
                )
        except subprocess.TimeoutExpired:
            return ProviderResult(request.request_id, ResultStatus.TIMEOUT)
        except (OSError, UnicodeError):
            return failure
        if process is None:
            return ProviderResult(request.request_id, ResultStatus.CANCELLED)
        if process.returncode != 0 or not process.stdout:
            return failure
        return ProviderResult(request.request_id, ResultStatus.SUCCESS, Mp3Audio(process.stdout))


def _render(text: str) -> bytes:
    runtime = FrameworkRuntime()
    if not _pinned_framework(runtime):
        raise ValueError("Unsupported voice output Framework.")
    # Import/origin checks must run while the Framework execution gates are off.
    # The child owns its environment and handles only this one TTS request.
    fw = runtime.load_framework_for_audio_output()
    os.environ.update(
        FRAMEWORK_VOICE_OUTPUT_REAL_TTS="1",
        FRAMEWORK_VOICE_OUTPUT_ALLOW_PROVIDER_EXECUTION="1",
    )
    with fw.create_voice_output_session(
        project_root=runtime.fw_root, artifact_dir=Path.cwd(), real_tts_enabled=True,
    ) as session:
        result = session.speak(fw.VoiceOutputRequest(
            text=text, language_code=os.environ.get("OUTPUT_LANGUAGE_CODE", "ja"),
            requested_audio_format="mp3",
        ))
        ref = result.audio_artifact_ref
        if not result.audio_ready or ref is None:
            raise ValueError("Voice output unavailable.")
        try:
            if result.audio_format != "mp3":
                raise ValueError("Unexpected voice output format.")
            with session.open_artifact(ref) as audio:
                payload = audio.read(MAX_MP3_BYTES + 1)
        finally:
            if not session.delete_artifact(ref):
                raise OSError("Voice artifact could not be removed.")
    runtime.verify_loaded_origins()
    if len(payload) > MAX_MP3_BYTES:
        raise ValueError("Voice output too large.")
    return payload


def _main() -> int:
    if (os.environ.get("VOICEMYSTERY_ALLOW_REAL_API") != "1"
            or os.environ.get("VOICEMYSTERY_TTS_WORKER") != "1"):
        return 1
    protocol = sys.stdout.buffer
    logging.disable(logging.CRITICAL)
    with open(os.devnull, "w", encoding="utf-8") as sink, redirect_stdout(sink), redirect_stderr(sink):
        try:
            data = sys.stdin.buffer.read(_MAX_TEXT_BYTES + 1)
            if not data or len(data) > _MAX_TEXT_BYTES:
                return 1
            text = data.decode("utf-8")
            if not text.strip():
                return 1
            payload = _render(text)
        except Exception:
            return 1
    protocol.write(payload)
    protocol.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
