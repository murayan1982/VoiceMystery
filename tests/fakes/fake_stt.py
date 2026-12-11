"""Scripted transcription of opaque test inputs."""

from typing import Iterable

from bridge.provider_contract import ProviderResult, STTRequest
from tests.fakes.scripted_response import ResponseScript, ScriptedResponse


class FakeSTT:
    def __init__(self, responses: Iterable[ScriptedResponse[str]]) -> None:
        self._script: ResponseScript[STTRequest, str] = ResponseScript({None: responses})

    def transcribe(self, request: STTRequest) -> ProviderResult[str]:
        return self._script.next_result(request)
