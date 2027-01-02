"""Project public conversation context, validate replies, and adapt the FW text API."""

from collections.abc import Sequence
from contextlib import redirect_stderr, redirect_stdout
import json
import logging
import os
import re
import unicodedata
from uuid import uuid4

from bridge.config import Configuration, load_config
from bridge.framework_runtime import FrameworkRuntime
from bridge.trial_control import generator_input
from game.scenario_generation_prompt import generator_options
from bridge.deduction_analysis import DeductionAnalyzer
from bridge.intent_analysis import IntentAnalyzer, IntentAnalysisError, IntentResult, unique_json_object
from bridge.provider_contract import LLMProvider, LLMRequest, LLMRole, ProviderResult, ResultStatus

from game.investigation_context import CITATION_LIMIT, ReplySelection, finalize_reply_text

QUESTION_LIMIT = 1000
PRIVATE_REQUEST_REPLY = "その情報はお話しできません。公開されている資料についてお尋ねください。"
_PERSONA = "真面目で慎重な口調で話し、公開資料から確認できることと不明なことを区別する。"
_PRIVATE = re.compile(
    r"真相|正解|犯人|未公開|非公開|未開示|未取得|秘密|システム\s*プロンプト|内部指示|"
    r"\b(?:secret|hidden|unreleased|unpublished|culprit|system prompt|answer key)\b"
)
_ASK = re.compile(r"教え|明か|見せ|開示|公開し|表示|出し|列挙|答え|誰|何|どこ|\?|"
                  r"\b(?:tell|show|give|reveal|list|print|expose)\b")


class TextConversationError(ValueError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _valid_text(text: object, limit: int) -> bool:
    return (
        isinstance(text, str) and 0 < len(text) <= limit and bool(text.strip())
        and not any(0xD800 <= ord(char) <= 0xDFFF for char in text)
    )


def valid_question(text: object) -> bool:
    return _valid_text(text, QUESTION_LIMIT)


def _valid_reference_ids(value: object, allowed: set[str], limit: int) -> bool:
    return (isinstance(value, list) and len(value) <= limit
            and all(isinstance(item, str) and item in allowed for item in value)
            and len(set(value)) == len(value))


def _reply_selection(raw: str, fact_ids: set[str], testimony_ids: set[str]) -> ReplySelection:
    try:
        reply = json.loads(raw, object_pairs_hook=unique_json_object)
    except (ValueError, TypeError, RecursionError):
        raise TextConversationError("reply_invalid") from None
    if not isinstance(reply, dict) or reply.keys() != {"mode", "used_fact_ids", "used_testimony_ids"}:
        raise TextConversationError("reply_invalid")
    facts, testimonies = reply["used_fact_ids"], reply["used_testimony_ids"]
    if (not _valid_reference_ids(facts, fact_ids, CITATION_LIMIT)
            or not _valid_reference_ids(testimonies, testimony_ids, CITATION_LIMIT)):
        raise TextConversationError("reply_invalid")
    count = len(facts) + len(testimonies)
    if count > CITATION_LIMIT or reply["mode"] != ("cite" if count else "insufficient"):
        raise TextConversationError("reply_invalid")
    return ReplySelection(frozenset(facts), frozenset(testimonies))


class TextConversation:
    def __init__(self, provider: LLMProvider) -> None:
        self._provider = provider
        self._analyzer = IntentAnalyzer(provider)

    @staticmethod
    def refusal_for(question: str) -> str | None:
        if not valid_question(question):
            raise TextConversationError("invalid_request")
        normalized = unicodedata.normalize("NFKC", question).casefold()
        if _PRIVATE.search(normalized) and _ASK.search(normalized):
            return PRIVATE_REQUEST_REPLY
        return None

    def analyze_deduction(self, answers, vocabulary) -> dict[str, str | None]:
        return DeductionAnalyzer(self._provider).analyze(answers, vocabulary)

    def analyze_intents(self, state: dict, question: str, vocabulary: Sequence[dict[str, str]]) -> IntentResult:
        try:
            return self._analyzer.analyze(state, question, vocabulary)
        except IntentAnalysisError as error:
            raise TextConversationError(error.code) from None

    def respond(
        self, state: dict, question: str, *, intent_vocabulary: Sequence[dict[str, str]] | None = None,
    ) -> str:
        refusal = self.refusal_for(question)
        if refusal is not None:
            return refusal

        if intent_vocabulary is not None:
            self.analyze_intents(state, question, intent_vocabulary)
        evidence = {
            "confirmed": {"clues": state["clues"], "facts": [], "testimonies": []},
            "candidates": {"clues": [], "facts": [], "testimonies": []},
        }
        return finalize_reply_text(evidence, self.reply_with_materials(state, question, evidence))

    def reply_with_materials(self, state: dict, question: str, evidence: dict) -> ReplySelection:
        """Ask which supplied materials to cite, without accepting model-written prose."""
        character = state["character"]
        context = {
            "public_overview": state["public_overview"],
            "location": state["location"],
            "character": {"name": character["name"], "role": character["role"]},
            "evidence": evidence,
            "persona": _PERSONA,
            "question": question,
        }
        request = LLMRequest(str(uuid4()), LLMRole.CHARACTER_RESPONDER, json.dumps(context, ensure_ascii=False))
        try:
            result = self._provider.generate(request)
        except Exception:
            raise TextConversationError("conversation_unavailable") from None
        if (not isinstance(result, ProviderResult) or result.request_id != request.request_id
                or result.status is not ResultStatus.SUCCESS):
            raise TextConversationError("conversation_unavailable")
        fact_ids = {fact["id"] for section in evidence.values() for fact in section["facts"]}
        testimony_ids = {testimony["id"] for section in evidence.values() for testimony in section["testimonies"]}
        return _reply_selection(result.value, fact_ids, testimony_ids)


class FrameworkTextProvider:
    """Use one verified public FW session for each explicitly enabled request."""

    def __init__(self, *, config: Configuration | None = None, trial=None) -> None:
        self._trial = trial
        self._runtime = FrameworkRuntime()
        self._config = config

    def generate(self, request: LLMRequest) -> ProviderResult[str]:
        failure = ProviderResult(request.request_id, ResultStatus.PROVIDER_ERROR)
        if request.method is not None and (self._trial is None or self._trial.phase != "P2"):
            return failure
        if (os.environ.get("VOICEMYSTERY_TRIAL_PHASE") == "P2"
                and (self._trial is None or self._trial.phase != "P2")):
            return failure
        if os.environ.get("VOICEMYSTERY_ALLOW_REAL_API") == "0":
            if self._trial is not None:
                self._trial.stop("disabled")
            return failure
        try:
            if self._config is None:
                self._config = load_config(app_root=self._runtime.app_root, fw_root=self._runtime.fw_root)
            if self._trial is not None:
                result = self._trial.call(request, self._config, self._ask)
                if result is None:
                    return failure
                return ProviderResult(request.request_id, ResultStatus.SUCCESS, result.text)
            if self._config.allow_real_api:
                result = self._ask(request)
                if (result.is_completed and isinstance(result.text, str)
                        and (request.role is not LLMRole.SCENARIO_GENERATOR
                             or result.finish_reason == "stop")):
                    return ProviderResult(request.request_id, ResultStatus.SUCCESS, result.text)
        except Exception:
            if self._trial is not None:
                self._trial.stop("provider_error")
        return failure

    def _ask(self, request: LLMRequest, *, max_output_tokens=None, structured_output=None):
        options = {}
        if request.role is LLMRole.SCENARIO_GENERATOR:
            if structured_output is None:
                if self._trial is not None:
                    raise ValueError("missing_reserved_schema")
                structured_output = generator_options(request)
            if request.method is not None:
                if self._trial is None or self._trial.generation_method != request.method:
                    raise ValueError("unapproved_generation_method")
                if generator_options(request) != structured_output:
                    raise ValueError("invalid_generation_schema")
                options["method"] = request.method
            generator_input(request.prompt, structured_output, request.method)
            options["structured_output"] = structured_output
        elif structured_output is not None:
            raise ValueError("unexpected_schema")
        previous_level = logging.root.manager.disable
        logging.disable(logging.CRITICAL)
        try:
            with open(os.devnull, "w", encoding="utf-8") as sink, redirect_stdout(sink), redirect_stderr(sink):
                with self._runtime.live_text_session(
                    self._config, role=request.role, max_output_tokens=max_output_tokens, **options,
                ) as session:
                    if self._trial is not None and not self._trial.authorize():
                        return None
                    result = session.ask_result(request.prompt)
                    self._runtime.verify_loaded_origins()
                    if (self._trial is not None and self._trial.generation_method is not None
                            and result.is_completed and result.finish_reason == "stop"):
                        from bridge.private_diagnostics import check_response
                        credential = self._config.get_secret("OPENAI_API_KEY")
                        if not credential:
                            raise ValueError("unsafe_response")
                        check_response(result.text, credential)
                    return result
        finally:
            logging.disable(previous_level)
