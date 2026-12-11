"""Scripted TTS that delivers test markers without touching audio."""

from typing import Iterable

from bridge.provider_contract import FakeAudioRef, ProviderResult, TTSRequest
from tests.fakes.scripted_response import ResponseScript, ScriptedResponse


class FakeTTS:
    def __init__(self, responses: Iterable[ScriptedResponse[FakeAudioRef]]) -> None:
        self._script: ResponseScript[TTSRequest, FakeAudioRef] = ResponseScript(
            {None: responses}
        )

    def synthesize(self, request: TTSRequest) -> ProviderResult[FakeAudioRef]:
        result = self._script.next_result(request)
        if result.value is not None and not isinstance(result.value, FakeAudioRef):
            raise TypeError("Fake TTS requires a test-only audio reference.")
        return result
