"""Review a reachable generated scenario without adopting or rewriting it."""

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
import json
from types import MappingProxyType
from threading import Event
from uuid import uuid4

from bridge.provider_contract import LLMProvider, LLMRequest, LLMRole, ProviderResult, ResultStatus
from game.generated_scenario_validation import (
    GeneratedScenarioValidationError, ReachabilityValidatedScenarioCandidate,
    validate_generated_reachability,
)
from game.scenario_generation import (
    ScenarioGenerationError, ScenarioGenerationRequest, UnvalidatedScenarioCandidate, ValidationCategory,
)
from game.scenario_schema import DEDUCTION_FIELDS

_MAX_BYTES = 8192
_CODES = (
    "truth_fact_conflict", "fact_conflict", "timeline_conflict",
    "testimony_truthfulness_conflict", "clue_conflict", "narrative_conflict",
)


@dataclass(frozen=True, slots=True)
class SemanticValidatedScenarioCandidate(ReachabilityValidatedScenarioCandidate):
    """The original bytes and route remain internal evidence, with no adoption authority."""


def _references(scenario: dict) -> set[str]:
    references = {"metadata", "world", "truth", "public_overview"}
    references.update(f"endings.{key}" for key in ("complete", "partial", "unresolved"))
    references.update(f"deduction_vocabulary.{key}" for key in DEDUCTION_FIELDS)
    for section in ("characters", "facts", "testimonies", "clues"):
        references.update(f"{section}:{item['id']}" for item in scenario[section])
    return references


def _prompt(scenario: dict, references: set[str]) -> str:
    instructions = (
        "真相と客観的事実、事実同士、証拠本文と参照先資料、公開概要・人物設定・結末の整合を調べる。"
        "最終確認、持出可能時間、持ち出し、最初の保管、紛失発覚、必要に応じた回収、聞き込み開始の"
        "順序と時刻を確認する。正解の保管場所は持ち出し後の最初の保管場所。"
        "虚偽・誤認・部分的な誤りは許容し、証言内容と事実に照らしてtruthfulnessと"
        "contradicts_fact_idsが妥当か確認する。存在しない事実で矛盾を解消しない。"
        "根拠不足、別解、公平性、漏洩だけを理由に拒否しない。"
        "出力はUTF-8で8192バイト以内のJSONオブジェクト。キーはverdictとfindingsだけ。"
        "整合ならconsistent、判定不能ならuncertainとし、findingsは空配列。"
        "意図しない矛盾があればinconsistentとし、findingsにcodeとreferencesだけの指摘を"
        "重複なく1〜16件入れる。codeは許可コードから1つ、referencesは許可参照から"
        "重複なく1〜4件選んだ文字列配列。自由記述は禁止。"
    )
    return json.dumps({
        "instructions": instructions, "codes": _CODES,
        "references": sorted(references), "scenario": scenario,
    }, ensure_ascii=False)


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def _verdict(text: str, allowed: set[str]) -> tuple[str, MappingProxyType | None]:
    if type(text) is not str or len(text) > _MAX_BYTES or len(text.encode("utf-8")) > _MAX_BYTES:
        raise ValueError
    data = json.loads(text, object_pairs_hook=_unique_object)
    if not isinstance(data, dict) or data.keys() != {"verdict", "findings"}:
        raise ValueError
    verdict, findings = data["verdict"], data["findings"]
    if not isinstance(findings, list):
        raise ValueError
    if verdict in ("consistent", "uncertain") and not findings:
        return verdict, None
    if verdict != "inconsistent" or not 1 <= len(findings) <= 16:
        raise ValueError
    seen = set()
    for finding in findings:
        if not isinstance(finding, dict) or finding.keys() != {"code", "references"}:
            raise ValueError
        code, refs = finding["code"], finding["references"]
        if code not in _CODES or not isinstance(refs, list) or not 1 <= len(refs) <= 4:
            raise ValueError
        if any(not isinstance(ref, str) or ref not in allowed for ref in refs):
            raise _ReviewReferenceError
        key = (code, frozenset(refs))
        if len(key[1]) != len(refs) or key in seen:
            raise _ReviewReferenceError
        seen.add(key)
    # Only a fully validated response can contribute to the diagnostic.
    counts = {code: 0 for code in _CODES}
    for code, _ in seen:
        counts[code] += 1
    return verdict, MappingProxyType({"total": len(seen), "counts": MappingProxyType(counts)})


def _check_cancelled(cancelled: Event | None) -> None:
    if cancelled is not None and cancelled.is_set():
        raise ScenarioGenerationError("cancelled")


class _ReviewReferenceError(ValueError):
    """A response referred to an identifier outside the permitted set."""


def _unavailable(result: str | None = None) -> GeneratedScenarioValidationError:
    return GeneratedScenarioValidationError(
        "validation_unavailable", ValidationCategory.VALIDATION_UNAVAILABLE, review_result=result,
    )


def _invalid_response(error: Exception) -> GeneratedScenarioValidationError:
    if isinstance(error, (json.JSONDecodeError, RecursionError)):
        return _unavailable("invalid_json")
    if isinstance(error, _ReviewReferenceError):
        return _unavailable("invalid_reference")
    return _unavailable("invalid_schema")


def validate_generated_semantics(
    request: ScenarioGenerationRequest,
    candidate: UnvalidatedScenarioCandidate,
    open_provider: Callable[[], AbstractContextManager[LLMProvider]],
    *,
    cancelled: Event | None = None,
) -> SemanticValidatedScenarioCandidate:
    """Use one reviewer call only after the original candidate passes VM-6c and VM-6d."""
    _check_cancelled(cancelled)
    validated = validate_generated_reachability(request, candidate)
    _check_cancelled(cancelled)
    try:
        scenario = validated.scenario_data()
        allowed = _references(scenario)
        review = LLMRequest(f"review-{uuid4()}", LLMRole.SCENARIO_REVIEWER, _prompt(scenario, allowed), case_id=validated.case_id)
    except GeneratedScenarioValidationError:
        raise
    except Exception:
        raise _unavailable() from None

    _check_cancelled(cancelled)
    result = None
    try:
        with open_provider() as provider:
            if cancelled is None or not cancelled.is_set():
                result = provider.generate(review)
    except Exception:
        _check_cancelled(cancelled)
        raise _unavailable("provider_error") from None
    _check_cancelled(cancelled)
    if not isinstance(result, ProviderResult) or result.request_id != review.request_id:
        raise _unavailable("provider_error")
    if result.status is ResultStatus.CANCELLED:
        raise ScenarioGenerationError("cancelled")
    if result.status is not ResultStatus.SUCCESS:
        raise _unavailable("provider_error")
    try:
        verdict, diagnostic = _verdict(result.value, allowed)
    except Exception as error:
        raise _invalid_response(error) from None
    if verdict == "inconsistent":
        failure = GeneratedScenarioValidationError("semantic_inconsistency", ValidationCategory.SEMANTIC_CONSISTENCY)
        failure.semantic_diagnostic = diagnostic
        raise failure
    if verdict != "consistent":
        raise _unavailable("uncertain")
    accepted = SemanticValidatedScenarioCandidate(
        validated.request_id, validated.case_id, validated.raw_json, validated.route,
    )
    _check_cancelled(cancelled)
    return accepted
