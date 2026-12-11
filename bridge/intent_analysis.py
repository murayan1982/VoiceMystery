"""Classify a question against the current case's public evidence and intent vocabulary."""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, DecimalException
import json
from uuid import uuid4

from bridge.provider_contract import LLMProvider, LLMRequest, LLMRole, ProviderResult, ResultStatus

_KEYS = {"intent_ids", "referenced_clue_ids", "interaction_style", "confidence"}
_STYLES = {"neutral", "polite", "empathetic", "accusatory", "contradiction"}


class IntentAnalysisError(ValueError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class IntentResult:
    intent_ids: tuple[str, ...]
    referenced_clue_ids: tuple[str, ...]
    interaction_style: str
    confidence: float


def unique_json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key.")
        result[key] = value
    return result


def _validate_ids(value: object, allowed: set[str], limit: int) -> tuple[str, ...]:
    if (not isinstance(value, list) or len(value) > limit
            or any(not isinstance(item, str) or item not in allowed for item in value)
            or len(set(value)) != len(value)):
        raise IntentAnalysisError("reply_invalid")
    return tuple(value)


def _parse_result(raw: object, intents: set[str], clues: set[str]) -> IntentResult:
    if not isinstance(raw, str):
        raise IntentAnalysisError("reply_invalid")
    try:
        data = json.loads(raw, object_pairs_hook=unique_json_object, parse_float=Decimal)
    except (ValueError, DecimalException, RecursionError):
        raise IntentAnalysisError("reply_invalid") from None
    if not isinstance(data, dict) or data.keys() != _KEYS:
        raise IntentAnalysisError("reply_invalid")

    style, confidence = data["interaction_style"], data["confidence"]
    if (not isinstance(style, str) or style not in _STYLES
            or type(confidence) not in (int, Decimal) or not 0 <= confidence <= 1):
        raise IntentAnalysisError("reply_invalid")
    return IntentResult(
        _validate_ids(data["intent_ids"], intents, 4),
        _validate_ids(data["referenced_clue_ids"], clues, 5),
        style,
        float(confidence),
    )


class IntentAnalyzer:
    def __init__(self, provider: LLMProvider) -> None:
        self._provider = provider

    def analyze(self, state: dict, question: str, vocabulary: Sequence[dict[str, str]]) -> IntentResult:
        character = state["character"]
        context = {
            "question": question,
            "public_overview": state["public_overview"],
            "location": state["location"],
            "character": {"name": character["name"], "role": character["role"]},
            "evidence": [
                {"id": clue["id"], "title": clue["title"], "text": clue["canonical_evidence"]}
                for clue in state["clues"]
            ],
            "intents": [
                {"id": intent["id"], "label": intent["label"], "description": intent["description"]}
                for intent in vocabulary
            ],
        }
        request = LLMRequest(str(uuid4()), LLMRole.INTENT_ANALYZER, json.dumps(context, ensure_ascii=False))
        try:
            result = self._provider.generate(request)
        except Exception:
            raise IntentAnalysisError("conversation_unavailable") from None
        if (not isinstance(result, ProviderResult) or result.request_id != request.request_id
                or result.status is not ResultStatus.SUCCESS):
            raise IntentAnalysisError("conversation_unavailable")
        return _parse_result(
            result.value, {intent["id"] for intent in context["intents"]},
            {clue["id"] for clue in context["evidence"]},
        )
