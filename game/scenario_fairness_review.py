"""Review fairness and replay the proposed route without modifying game state."""

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
import json
from threading import Event
from typing import Any
from uuid import uuid4

from bridge.provider_contract import LLMProvider, LLMRequest, LLMRole, ProviderResult, ResultStatus
from game.clue_state import ClueState, register_clues
from game.disclosure_rules import select_disclosure_candidates
from game.generated_scenario_validation import GeneratedScenarioValidationError
from game.scenario_generation import (
    ScenarioGenerationError, ScenarioGenerationRequest, UnvalidatedScenarioCandidate, ValidationCategory,
)
from game.scenario_reachability import ReachabilityRoute, ReachabilityStep
from game.scenario_schema import DEDUCTION_FIELDS
from game.scenario_semantic_review import (
    SemanticValidatedScenarioCandidate, _ReviewReferenceError, _check_cancelled, _invalid_response,
    _unique_object, _unavailable,
    validate_generated_semantics,
)

_CODES = (
    "insufficient_evidence", "reasonable_alternative", "unnatural_question",
    "unsupported_dependency", "biased_vocabulary",
)
_MAX_BYTES = 8192


@dataclass(frozen=True, slots=True)
class FairnessValidatedScenarioCandidate(SemanticValidatedScenarioCandidate):
    """Keep both routes and verified references, without retaining the review response."""

    fairness_route: ReachabilityRoute = field(repr=False)
    evidence: tuple[tuple[str, tuple[str, ...]], ...] = field(repr=False)
    question_bases: tuple[tuple[str, ...], ...] = field(repr=False)


def _public_info(scenario: dict) -> dict[str, str]:
    npc = next(person for person in scenario["characters"] if person["interactive"])
    return {
        "metadata.title": scenario["metadata"]["title"],
        "public_overview": scenario["public_overview"],
        "world.location": scenario["world"]["location"],
        "interactive_character.name": npc["name"],
        "interactive_character.role": npc["role"],
    }


def _targets(scenario: dict) -> set[str]:
    return {"scenario", *DEDUCTION_FIELDS, *(f"intent:{item['id']}" for item in scenario["intents"])}


def _prompt(scenario: dict, route: ReachabilityRoute) -> str:
    instructions = (
        "推理の公平性を評価する。真相は比較専用で、プレイヤーは知らない。持出人・方法・動機・"
        "最初の保管場所を、実際に取得できる必須証拠のcanonical_evidenceから一意に導けるか、"
        "合理的な別解を排除できるか確認する。正解IDの転記や非公開事実・採点・真偽フラグだけを"
        "根拠にしない。虚偽証言は取得可能な反証で判断できれば許容する。創作、表情・心理値だけの"
        "推測、現地調査、別NPCへの質問に依存しない。回答語彙と意図の中立性を確認し、"
        "単一事件の正解位置だけで拒否しない。参考経路以外の自然な経路も認める。"
        "UTF-8で8192バイト以内のJSONオブジェクトを返す。キーはverdict、route、deductions、findingsのみ。"
        "fairならfindingsは空配列。routeは全必須証拠を取得する0〜4ターンの配列。"
        "各ターンは単一のintent_idとbasisのみ。新規証拠を取得し、意図の再使用は可能。"
        "basisはpublicのキーまたは開始時点の取得済みclues:証拠IDから自然な質問の根拠を"
        "重複なく1〜4件選ぶ。deductionsはactor、method、motive、locationの4項目のみ。"
        "各項目は語彙内のanswer_idと、対応するdeduction_rules内の取得済み必須証拠の"
        "clue_idsを重複なく1〜5件。unfairならrouteは空配列、deductionsは空オブジェクト、"
        "findingsは許可コードと対象のcode、targetのみの重複しない指摘1〜16件。"
        "uncertainならrouteとfindingsは空配列、deductionsは空オブジェクト。自由記述は禁止。"
    )
    return json.dumps({
        "instructions": instructions, "scenario": scenario, "public": _public_info(scenario),
        "reachability": {
            "initial_clue_ids": route.initial_clue_ids,
            "steps": [{"intent_ids": step.intent_ids, "clue_ids": step.clue_ids} for step in route.steps],
        },
        "codes": _CODES, "targets": sorted(_targets(scenario)),
    }, ensure_ascii=False)


def _object(value: Any, keys: set[str]) -> dict:
    if not isinstance(value, dict) or value.keys() != keys:
        raise ValueError
    return value


def _ids(value: Any, allowed: set[str], limit: int) -> tuple[str, ...]:
    if not isinstance(value, list) or not 1 <= len(value) <= limit:
        raise ValueError
    if any(not isinstance(item, str) or item not in allowed for item in value):
        raise _ReviewReferenceError
    if len(set(value)) != len(value):
        raise _ReviewReferenceError
    return tuple(value)


def _response(text: str, scenario: dict) -> dict:
    if type(text) is not str or len(text) > _MAX_BYTES or len(text.encode("utf8")) > _MAX_BYTES:
        raise ValueError
    data = _object(json.loads(text, object_pairs_hook=_unique_object), {"verdict", "route", "deductions", "findings"})
    verdict, findings = data["verdict"], data["findings"]
    if verdict == "fair":
        if findings != [] or not isinstance(data["route"], list) or len(data["route"]) > 4:
            raise ValueError
        _object(data["deductions"], set(DEDUCTION_FIELDS))
        return data
    if data["route"] != [] or data["deductions"] != {}:
        raise ValueError
    if verdict == "uncertain" and findings == []:
        return data
    if verdict != "unfair":
        raise ValueError
    if not isinstance(findings, list) or not 1 <= len(findings) <= 16:
        raise ValueError
    targets = _targets(scenario)
    seen = set()
    for item in findings:
        finding = _object(item, {"code", "target"})
        code, target = finding["code"], finding["target"]
        if code not in _CODES or not isinstance(target, str) or target not in targets or (code, target) in seen:
            raise _ReviewReferenceError
        seen.add((code, target))
    return data


def _replay(scenario: dict, initial: tuple[str, ...], turns: list) -> tuple[ReachabilityRoute, tuple, ClueState]:
    state = register_clues(scenario, ClueState(), initial)
    public = set(_public_info(scenario))
    intents = {item["id"] for item in scenario["intents"]}
    steps = []
    bases = []
    for item in turns:
        turn = _object(item, {"intent_id", "basis"})
        intent = turn["intent_id"]
        if not isinstance(intent, str) or intent not in intents:
            raise _ReviewReferenceError
        available = public | {f"clues:{key}" for key in state.discovered_clue_ids}
        bases.append(_ids(turn["basis"], available, 4))
        clues = select_disclosure_candidates(scenario, state, (intent,))
        if not clues:
            raise ValueError
        updated = register_clues(scenario, state, clues)
        if not state.discovered_clue_ids < updated.discovered_clue_ids:
            raise ValueError
        state = updated
        steps.append(ReachabilityStep((intent,), clues))
    if any(clue["required"] and clue["id"] not in state.discovered_clue_ids for clue in scenario["clues"]):
        raise ValueError
    return ReachabilityRoute(initial, tuple(steps)), tuple(bases), state


def _evidence(scenario: dict, state: ClueState, deductions: dict) -> tuple[tuple[str, tuple[str, ...]], ...]:
    acquired = {clue["id"] for clue in scenario["clues"] if clue["required"]} & state.discovered_clue_ids
    evidence = []
    for key in DEDUCTION_FIELDS:
        answer = _object(deductions[key], {"answer_id", "clue_ids"})
        vocabulary = {option["id"] for option in scenario["deduction_vocabulary"][key]}
        if answer["answer_id"] != scenario["truth"][f"{key}_id"] or answer["answer_id"] not in vocabulary:
            raise _ReviewReferenceError
        allowed = acquired.intersection(scenario["deduction_rules"][key]["evidence_clue_ids"])
        evidence.append((key, _ids(answer["clue_ids"], allowed, 5)))
    return tuple(evidence)


def validate_generated_fairness(
    request: ScenarioGenerationRequest,
    candidate: UnvalidatedScenarioCandidate,
    open_provider: Callable[[], AbstractContextManager[LLMProvider]],
    *,
    cancelled: Event | None = None,
) -> FairnessValidatedScenarioCandidate:
    """Run the semantic stage once, then check one independent fairness response."""
    _check_cancelled(cancelled)
    validated = validate_generated_semantics(request, candidate, open_provider, cancelled=cancelled)
    _check_cancelled(cancelled)
    try:
        scenario = validated.scenario_data()
        review = LLMRequest(f"fairness-{uuid4()}", LLMRole.SCENARIO_REVIEWER, _prompt(scenario, validated.route), case_id=validated.case_id)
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
        data = _response(result.value, scenario)
        if data["verdict"] == "fair":
            route, bases, state = _replay(scenario, validated.route.initial_clue_ids, data["route"])
            evidence = _evidence(scenario, state, data["deductions"])
    except Exception as error:
        _check_cancelled(cancelled)
        raise _invalid_response(error) from None
    _check_cancelled(cancelled)
    if data["verdict"] == "unfair":
        raise GeneratedScenarioValidationError("fairness_violation", ValidationCategory.FAIRNESS)
    if data["verdict"] == "uncertain":
        raise _unavailable("uncertain")
    accepted = FairnessValidatedScenarioCandidate(
        validated.request_id, validated.case_id, validated.raw_json, validated.route, route, evidence, bases,
    )
    _check_cancelled(cancelled)
    return accepted
