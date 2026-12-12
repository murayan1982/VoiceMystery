"""Interpret player answers using only the case's neutral vocabulary."""

from collections.abc import Mapping, Sequence
import json
from uuid import uuid4

from bridge.intent_analysis import unique_json_object
from bridge.provider_contract import LLMProvider, LLMRequest, LLMRole, ProviderResult, ResultStatus
from game.scenario_schema import DEDUCTION_FIELDS


class DeductionAnalysisError(ValueError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def valid_answers(answers: object) -> bool:
    return (
        isinstance(answers, dict) and answers.keys() == set(DEDUCTION_FIELDS)
        and all(isinstance(value, str) and len(value) <= 1000
                and not any(0xD800 <= ord(char) <= 0xDFFF for char in value)
                for value in answers.values())
    )


class DeductionAnalyzer:
    def __init__(self, provider: LLMProvider) -> None:
        self._provider = provider

    def analyze(
        self, answers: dict[str, str], vocabulary: Mapping[str, Sequence[Mapping]],
    ) -> dict[str, str | None]:
        if not any(answer.strip() for answer in answers.values()):
            return dict.fromkeys(DEDUCTION_FIELDS)

        neutral = {
            field: [{"id": item["id"], "label": item["label"], "aliases": list(item["aliases"])}
                    for item in vocabulary[field]]
            for field in DEDUCTION_FIELDS
        }
        request = LLMRequest(str(uuid4()), LLMRole.DEDUCTION_ANALYZER,
                             json.dumps({"answers": answers, "vocabulary": neutral}, ensure_ascii=False))
        try:
            result = self._provider.generate(request)
        except Exception:
            raise DeductionAnalysisError("deduction_unavailable") from None
        if (not isinstance(result, ProviderResult) or result.request_id != request.request_id
                or result.status is not ResultStatus.SUCCESS):
            raise DeductionAnalysisError("deduction_unavailable")
        try:
            parsed = json.loads(result.value, object_pairs_hook=unique_json_object)
        except (TypeError, ValueError, RecursionError):
            raise DeductionAnalysisError("deduction_invalid") from None
        if not isinstance(parsed, dict) or parsed.keys() != answers.keys():
            raise DeductionAnalysisError("deduction_invalid")
        for field, value in parsed.items():
            if value is not None and (
                not isinstance(value, str) or not answers[field].strip()
                or value not in {item["id"] for item in neutral[field]}
            ):
                raise DeductionAnalysisError("deduction_invalid")
        return parsed
