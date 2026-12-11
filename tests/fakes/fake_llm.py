"""Scripted text generation for the five LLM roles."""

from typing import Iterable, Mapping

from bridge.provider_contract import LLMRequest, LLMRole, ProviderResult
from tests.fakes.scripted_response import ResponseScript, ScriptedResponse


class FakeLLM:
    def __init__(
        self, responses: Mapping[LLMRole, Iterable[ScriptedResponse[str]]]
    ) -> None:
        self._script: ResponseScript[LLMRequest, str] = ResponseScript(dict(responses))

    @property
    def calls(self) -> tuple[LLMRequest, ...]:
        return self._script.calls

    @property
    def call_count(self) -> int:
        return len(self.calls)

    def generate(self, request: LLMRequest) -> ProviderResult[str]:
        return self._script.next_result(request, role=request.role)
