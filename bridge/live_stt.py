"""Explicitly enabled STT through the isolated Framework public file-input API."""

from contextlib import redirect_stderr, redirect_stdout
from importlib.util import find_spec
import json
import logging
import os
from pathlib import Path
import subprocess
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bridge.audio_worker import AudioWorker
from bridge.config import Configuration
from bridge.framework_runtime import FW_PACKAGES, FrameworkRuntime
from bridge.provider_contract import ProviderResult, ResultStatus, STTRequest
from bridge.voice_audio import MAX_FRAMES, RecordingStore, SAMPLE_RATE

_MAX_WAV_BYTES = MAX_FRAMES * 2 + 4096
_MAX_RESPONSE_BYTES = 8192
_WORKER_TIMEOUT_SECONDS = 35


def configured_stt(config: Configuration, recordings: RecordingStore) -> "_FrameworkSTT | None":
    """Report a usable local connection without starting Framework or an SDK."""
    if not config.allow_real_api or not config.get_secret("OPENAI_API_KEY").strip():
        return None
    runtime = FrameworkRuntime()
    if (not all((runtime.fw_root / name / "__init__.py").is_file() for name in FW_PACKAGES)
            or find_spec("openai") is None):
        return None
    return _FrameworkSTT(config, runtime, recordings)


class _FrameworkSTT(AudioWorker):
    def __init__(self, config: Configuration, runtime: FrameworkRuntime, recordings: RecordingStore) -> None:
        super().__init__()
        self._config = config
        self._runtime = runtime
        self._recordings = recordings

    @staticmethod
    def _open_worker(path: Path, environment: dict[str, str]) -> subprocess.Popen:
        return subprocess.Popen(
            [sys.executable, "-I", "-B", str(Path(__file__).resolve())],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            cwd=path.parent, env=environment,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    def _run_worker(self, path: Path, environment: dict[str, str]) -> subprocess.CompletedProcess | None:
        return self.run(
            lambda: self._open_worker(path, environment),
            os.fsencode(path), timeout=_WORKER_TIMEOUT_SECONDS,
        )

    def transcribe(self, request: STTRequest) -> ProviderResult[str]:
        failure = ProviderResult(request.request_id, ResultStatus.PROVIDER_ERROR)
        path = self._recordings.path_for(request.audio_ref)
        if path is None or not self._config.allow_real_api:
            return failure
        credential = self._config.get_secret("OPENAI_API_KEY").strip()
        if not credential:
            return failure
        environment = self._runtime.worker_environment(self._config, temp_root=path.parent, host=os.environ)
        environment.update(VOICEMYSTERY_ALLOW_REAL_API="1", OPENAI_API_KEY=credential)
        # Capture provider output in a separate process so text/FW and IPC stdout
        # can keep their respective behaviour even when cancelled work overlaps.
        try:
            process = self._run_worker(path, environment)
            if process is None:
                return ProviderResult(request.request_id, ResultStatus.CANCELLED)
            if process.returncode != 0 or len(process.stdout) > _MAX_RESPONSE_BYTES:
                return failure
            response = json.loads(process.stdout)
        except subprocess.TimeoutExpired:
            return ProviderResult(request.request_id, ResultStatus.TIMEOUT)
        except (OSError, ValueError, RecursionError):
            return failure
        if not isinstance(response, dict):
            return failure
        if response == {"status": "cancelled"}:
            return ProviderResult(request.request_id, ResultStatus.CANCELLED)
        if (response.keys() == {"status", "text"} and response["status"] == "success"
                and isinstance(response["text"], str) and credential not in response["text"]):
            return ProviderResult(request.request_id, ResultStatus.SUCCESS, response["text"])
        return failure


def _recognize(path: Path, credential: str, language: str) -> dict[str, str]:
    runtime = FrameworkRuntime()
    with runtime.live_voice_input_session(
        credential=credential, language=language, max_audio_bytes=_MAX_WAV_BYTES,
    ) as (fw, session):
        audio = fw.VoiceInputAudioSource.from_file_path(
            str(path), audio_format=fw.VoiceInputAudioFormat.wav(sample_rate_hz=SAMPLE_RATE, channel_count=1),
            language=language, max_duration_ms=30_000,
        )
        result = session.transcribe_audio_result(
            audio, request=fw.VoiceInputRequest(language=language, max_duration_ms=30_000),
        )
        runtime.verify_loaded_origins()
    if result.outcome == "interrupted":
        return {"status": "cancelled"}
    if result.is_completed and isinstance(result.text, str) and len(result.text) <= 1000:
        return {"status": "success", "text": result.text}
    return {"status": "failed"}


def _main() -> int:
    if os.environ.get("VOICEMYSTERY_ALLOW_REAL_API") != "1":
        return 1
    credential = os.environ.pop("OPENAI_API_KEY", "").strip()
    path = Path(os.fsdecode(sys.stdin.buffer.read(32768)))
    if (not credential.strip() or not path.is_absolute()
            or path != Path.cwd() / "capture.wav" or not path.is_file()):
        return 1
    protocol = sys.stdout
    logging.disable(logging.CRITICAL)
    with open(os.devnull, "w", encoding="utf-8") as sink, redirect_stdout(sink), redirect_stderr(sink):
        try:
            response = _recognize(path, credential, os.environ.get("INPUT_LANGUAGE_CODE", "ja"))
        except Exception:
            return 1
    print(json.dumps(response, ensure_ascii=True), file=protocol, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
