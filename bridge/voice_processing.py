"""Correlate audio operations without access to game state or UI."""

from collections.abc import Callable
from contextlib import closing
from math import isfinite
from pathlib import Path
import re
from threading import TIMEOUT_MAX, BoundedSemaphore, Condition, Lock, Thread
from time import monotonic
from typing import TYPE_CHECKING, Generic, TypeVar
from uuid import uuid4

from bridge.framework_runtime import FrameworkRuntime
from bridge.provider_contract import (
    AudioArtifactRef, FakeAudioRef, ProviderResult, ResultStatus,
    STTProvider, STTRequest, TTSProvider, TTSRequest,
)
from bridge.voice_audio import RecordingStore, SAMPLE_RATE

if TYPE_CHECKING:
    from bridge.config import Configuration

type AudioReference = AudioArtifactRef | FakeAudioRef
_Value = TypeVar("_Value")
_AUDIO_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")


def _nonblank_text(value: object) -> bool:
    return (isinstance(value, str) and bool(value.strip())
            and not any(0xD800 <= ord(char) <= 0xDFFF for char in value))


def _valid_audio_ref(value: object) -> bool:
    if isinstance(value, AudioArtifactRef):
        return isinstance(value.artifact_id, str) and _AUDIO_ID.fullmatch(value.artifact_id) is not None
    return isinstance(value, FakeAudioRef) and _nonblank_text(value.test_id)


class AudioOperation(Generic[_Value]):
    """A request-scoped outcome. Cancelling suppresses delivery while the provider drains."""

    def __init__(self, timeout: float) -> None:
        if not isfinite(timeout) or timeout <= 0:
            raise ValueError("Audio timeout must be finite and positive.")
        self._request_id = str(uuid4())
        self._deadline = monotonic() + timeout
        self._ready = Condition()
        self._result: ProviderResult[_Value] | None = None

    @property
    def request_id(self) -> str:
        return self._request_id

    def _settle(self, result: ProviderResult[_Value]) -> bool:
        with self._ready:
            if self._result is not None:
                return False
            expired = monotonic() >= self._deadline
            self._result = ProviderResult(self.request_id, ResultStatus.TIMEOUT) if expired else result
            self._ready.notify_all()
            return not expired

    def cancel(self) -> bool:
        return self._settle(ProviderResult(self.request_id, ResultStatus.CANCELLED))

    def result(self) -> ProviderResult[_Value]:
        """Wait off the UI thread until a correlated result, cancellation or timeout."""
        with self._ready:
            while self._result is None:
                remaining = self._deadline - monotonic()
                if remaining <= 0:
                    self._settle(ProviderResult(self.request_id, ResultStatus.TIMEOUT))
                else:
                    self._ready.wait(min(remaining, TIMEOUT_MAX))
            return self._result

    def _pending(self) -> bool:
        with self._ready:
            if self._result is None and monotonic() >= self._deadline:
                self._settle(ProviderResult(self.request_id, ResultStatus.TIMEOUT))
            return self._result is None


class VoiceProcessor:
    """Own one current request in each direction and cap outstanding provider calls."""

    def __init__(self, stt: STTProvider, tts: TTSProvider, *, recordings: RecordingStore | None = None) -> None:
        self._stt = stt
        self._tts = tts
        self._recordings = recordings if recordings is not None else RecordingStore()
        self._lock = Lock()
        self._slots = BoundedSemaphore(4)
        self._current: dict[str, AudioOperation] = {}

    def transcribe(self, wav: bytes, *, timeout: float = 45) -> AudioOperation[str]:
        """Stage capture bytes and start transcription without blocking the caller."""
        operation = AudioOperation[str](timeout)
        request_id = operation.request_id

        def call() -> ProviderResult[str]:
            with self._recordings.stage(request_id, wav):
                if not operation._pending():
                    return ProviderResult(request_id, ResultStatus.CANCELLED)
                return self._stt.transcribe(STTRequest(request_id, request_id))

        self._launch("stt", operation, call, _nonblank_text)
        return operation

    def synthesize(self, confirmed_text: str, *, timeout: float = 45) -> AudioOperation[AudioReference]:
        """Start TTS for text supplied by the caller, without resolving or playing audio."""
        operation = AudioOperation[AudioReference](timeout)
        request_id = operation.request_id

        def call() -> ProviderResult[AudioReference]:
            if not _nonblank_text(confirmed_text):
                return ProviderResult(request_id, ResultStatus.PROVIDER_ERROR)
            return self._tts.synthesize(TTSRequest(request_id, confirmed_text))

        self._launch("tts", operation, call, _valid_audio_ref)
        return operation

    def is_current(self, request_id: str) -> bool:
        """Allow the state owner to discard a completion after a subsequent operation."""
        with self._lock:
            return any(operation.request_id == request_id for operation in self._current.values())

    def _launch(
        self, lane: str, operation: AudioOperation[_Value], call: Callable[[], ProviderResult[_Value]],
        valid_value: Callable[[object], bool],
    ) -> None:
        with self._lock:
            previous = self._current.get(lane)
            if previous is not None:
                previous.cancel()
            self._current[lane] = operation

        request_id = operation.request_id
        if not self._slots.acquire(blocking=False):
            operation._settle(ProviderResult(request_id, ResultStatus.PROVIDER_ERROR))
            return

        def run() -> None:
            try:
                if not operation._pending():
                    return
                result = call()
                if (not isinstance(result, ProviderResult) or result.request_id != request_id
                        or (result.status is ResultStatus.SUCCESS and not valid_value(result.value))):
                    result = ProviderResult(request_id, ResultStatus.PROVIDER_ERROR)
            except TimeoutError:
                result = ProviderResult(request_id, ResultStatus.TIMEOUT)
            except Exception:
                result = ProviderResult(request_id, ResultStatus.PROVIDER_ERROR)
            finally:
                self._slots.release()
            operation._settle(result)

        try:
            Thread(target=run, name=f"voice-{lane}", daemon=True).start()
        except RuntimeError:
            self._slots.release()
            operation._settle(ProviderResult(request_id, ResultStatus.PROVIDER_ERROR))


class FrameworkMockVoiceProvider:
    """Use the existing guarded FW mock APIs in a credential-free isolated worker."""

    def __init__(self, runtime: FrameworkRuntime, config: "Configuration", *, project_root: Path) -> None:
        self._runtime = runtime
        self._config = config
        self._project_root = project_root

    def transcribe(self, request: STTRequest) -> ProviderResult[str]:
        fw = self._runtime.load_framework()
        config = self._config
        with closing(self._runtime.create_voice_input_session(config, project_root=self._project_root)) as session:
            audio = fw.VoiceInputAudioSource.from_opaque_id(
                request.audio_ref,
                audio_format=fw.VoiceInputAudioFormat.wav(sample_rate_hz=SAMPLE_RATE, channel_count=1),
                language=config.input_language_code,
            )
            result = session.transcribe_audio_result(
                audio, request=fw.VoiceInputRequest(language=config.input_language_code, max_duration_ms=30_000)
            )
        if result.is_completed and _nonblank_text(result.text):
            return ProviderResult(request.request_id, ResultStatus.SUCCESS, result.text)
        if result.outcome == "interrupted":
            return ProviderResult(request.request_id, ResultStatus.CANCELLED)
        return ProviderResult(request.request_id, ResultStatus.PROVIDER_ERROR)

    def synthesize(self, request: TTSRequest) -> ProviderResult[AudioReference]:
        fw = self._runtime.load_framework()
        config = self._config
        with closing(self._runtime.create_voice_output_session(config, project_root=self._project_root)) as session:
            result = session.speak(fw.VoiceOutputRequest(text=request.text, language_code=config.output_language_code))
        artifact = result.audio_artifact_ref
        if result.audio_ready and result.audio_handoff_kind == "audio_artifact_ref" and artifact is not None:
            reference = AudioArtifactRef(artifact.artifact_id)
            if _valid_audio_ref(reference):
                return ProviderResult(request.request_id, ResultStatus.SUCCESS, reference)
        return ProviderResult(request.request_id, ResultStatus.PROVIDER_ERROR)
