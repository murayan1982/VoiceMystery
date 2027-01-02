"""Typed boundaries for provider calls, independent of SDKs and game state."""

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Generic, Protocol, TypeVar


PROSE_METHOD = "skeleton-prose-v1"


class LLMRole(StrEnum):
    INTENT_ANALYZER = "intent_analyzer"
    CHARACTER_RESPONDER = "character_responder"
    DEDUCTION_ANALYZER = "deduction_analyzer"
    SCENARIO_GENERATOR = "scenario_generator"
    SCENARIO_REVIEWER = "scenario_reviewer"


class ResultStatus(StrEnum):
    SUCCESS = "success"
    PROVIDER_ERROR = "provider_error"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class LLMRequest:
    request_id: str = field(repr=False)
    role: LLMRole
    prompt: str = field(repr=False)
    case_id: str | None = field(default=None, repr=False)
    method: str | None = None
    prose_envelope: str | None = field(default=None, repr=False)

    def __post_init__(self):
        if self.method is None and self.prose_envelope is None:
            return
        if (self.method != PROSE_METHOD or self.role is not LLMRole.SCENARIO_GENERATOR
                or type(self.prose_envelope) is not str):
            raise ValueError("invalid_generation_method")


@dataclass(frozen=True, slots=True)
class STTRequest:
    """A transcription request with an opaque reference to captured audio."""

    request_id: str = field(repr=False)
    audio_ref: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class TTSRequest:
    request_id: str = field(repr=False)
    text: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class AudioArtifactRef:
    """Opaque reference for audio delivered by a real provider adapter."""

    artifact_id: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class Mp3Audio:
    """Bounded playback bytes copied from a closed Framework artifact stream."""

    data: bytes = field(repr=False)


@dataclass(frozen=True, slots=True)
class FakeAudioRef:
    """Test-only marker. Contains no audio or playback path."""

    test_id: str = field(repr=False)


_Payload = TypeVar("_Payload", covariant=True)


@dataclass(frozen=True, slots=True)
class ProviderResult(Generic[_Payload]):
    """Correlated result with a categorical error and no free-form diagnostics."""

    request_id: str = field(repr=False)
    status: ResultStatus
    value: _Payload | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.status, ResultStatus):
            raise ValueError("Invalid provider result status.")
        if self.status is ResultStatus.SUCCESS and self.value is None:
            raise ValueError("A successful provider result requires a value.")
        if self.status is not ResultStatus.SUCCESS and self.value is not None:
            raise ValueError("A failed provider result cannot carry a value.")


class LLMProvider(Protocol):
    def generate(self, request: LLMRequest) -> ProviderResult[str]:
        """Return raw response text for validation by the caller."""
        ...


class STTProvider(Protocol):
    def transcribe(self, request: STTRequest) -> ProviderResult[str]:
        ...


class TTSProvider(Protocol):
    def synthesize(
        self, request: TTSRequest
    ) -> ProviderResult[AudioArtifactRef | FakeAudioRef | Mp3Audio]:
        ...
