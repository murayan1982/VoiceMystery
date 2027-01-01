"""Process-local limits for an explicitly selected VM-6l trial phase."""

from collections import Counter
from dataclasses import dataclass
import os
import re
import json
from pathlib import Path
from threading import Event, RLock
from time import monotonic

from bridge.provider_contract import LLMRole
from game.scenario_generation_prompt import generation_format, generation_output

MODEL = "gpt-6-luna"
OUTPUT_LIMITS = {
    LLMRole.SCENARIO_GENERATOR: 8192,
    LLMRole.SCENARIO_REVIEWER: 2048,
    LLMRole.INTENT_ANALYZER: 1000,
    LLMRole.CHARACTER_RESPONDER: 1000,
    LLMRole.DEDUCTION_ANALYZER: 1000,
}
_ROLE_LIMITS = {
    "P2": {LLMRole.SCENARIO_GENERATOR: 4, LLMRole.SCENARIO_REVIEWER: 12},
    "P3": {LLMRole.INTENT_ANALYZER: 10, LLMRole.CHARACTER_RESPONDER: 10, LLMRole.DEDUCTION_ANALYZER: 1},
}
# Integer nano-USD. The two phase limits sum to 74 calls and USD 1.00.
_LIMITS = {"P2": (32, 600_000_000), "P3": (42, 400_000_000)}
_INPUT_LIMIT = 8000


def estimate_input(prompt: str) -> int:
    """P2-PREP's 1.5x estimate plus a system/message allowance, not a tokenizer."""
    non_ascii = sum(not ch.isascii() for ch in prompt)
    return 1024 + (len(prompt) + 2 * non_ascii + 1) // 2


def generator_input(prompt: str, options: dict) -> int:
    estimate = estimate_input(prompt + generation_format(options))
    if estimate > _INPUT_LIMIT:
        raise ValueError("input_limit")
    return estimate


@dataclass(frozen=True, slots=True)
class P2Continuation:
    """A trusted launcher must supply a separately approved, single-use scope."""

    trial_id: str
    case_id: str
    generator_limit: int
    reviewer_limit: int

    def __post_init__(self):
        if (type(self.trial_id) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", self.trial_id)
                or self.case_id != "CASE-002"
                or type(self.generator_limit) is not int or self.generator_limit != 1
                or type(self.reviewer_limit) is not int or not 0 <= self.reviewer_limit <= 3):
            raise ValueError("invalid continuation scope")


def _p2_directory() -> Path:
    # A single per-user ledger, independent of the checkout and requested output directory.
    return Path.home() / ".voicemystery" / "trial-control"


def _usage(value):
    return value if type(value) is int and value >= 0 else None


class TrialControl:
    """One phase, one serialized worker. Never reopen a phase log to reset its limits."""

    def __init__(self, phase, stream, *, continuation=None):
        self.phase = phase
        self._stream = stream
        self._lock = RLock()
        self._limit, self.remaining = _LIMITS[phase]
        self.calls = 0
        self.stopped = False
        self._stop_reason = None
        self._cases = {}
        self.case = None
        self._cancel = None
        self._continuation = continuation
        if phase == "P2":
            self._start_p2()
        elif continuation is not None:
            raise ValueError("unexpected continuation")
        else:
            self._record("start")

    def _start_p2(self):
        grant = self._continuation
        if (type(grant) is not P2Continuation or getattr(self._stream, "mode", None) != "x"
                or Path(self._stream.name) != _p2_directory() / "VM-6l-P2.jsonl"):
            raise ValueError("P2 requires separate approval and an exclusive ledger")
        self.calls = 7
        self.remaining = 507_336_000
        self._record("continuation", trial_id=grant.trial_id, case_id=grant.case_id,
                     prior_generator=6, prior_reviewer=1, prior_reserved_nano_usd=92_664_000,
                     adopted=0, generator_limit=grant.generator_limit, reviewer_limit=grant.reviewer_limit)

    @classmethod
    def from_environment(cls, env, config, *, continuation=None):
        phase = env.get("VOICEMYSTERY_TRIAL_PHASE")
        if phase is None:
            if continuation is not None:
                raise ValueError("missing trial phase")
            return None
        directory = Path(env.get("VOICEMYSTERY_TRIAL_DIR", ""))
        if (phase not in _LIMITS or not directory.is_absolute() or not directory.is_dir()
                or env.get("VOICEMYSTERY_PROVIDER") != "openai"
                or env.get("VOICEMYSTERY_MODEL") != MODEL
                or env.get("VOICEMYSTERY_ALLOW_REAL_API") != "1"
                or config is None or not config.allow_real_api
                or config.framework_provider != "openai" or config.model != MODEL):
            raise ValueError("invalid trial configuration")
        if phase == "P2":
            if (type(continuation) is not P2Continuation or directory != _p2_directory()
                    or directory.resolve() != directory
                    or getattr(config, "explicit_generator_model", False) is not True):
                raise ValueError("P2 continuation not authorized")
        elif continuation is not None:
            raise ValueError("unexpected continuation")
        stream = (directory / f"VM-6l-{phase}.jsonl").open("x", encoding="utf8")
        try:
            return cls(phase, stream, continuation=continuation)
        except Exception:
            stream.close()
            raise

    def _record(self, event, **details):
        row = dict(event=event, phase=self.phase, case=self.case, model=MODEL, calls=self.calls,
                   remaining_nano_usd=self.remaining, **details)
        try:
            line = json.dumps(row, ensure_ascii=True) + "\n"
            if self._stream.write(line) != len(line):
                raise OSError("incomplete trial record")
            self._stream.flush()
            if self._continuation is not None:
                os.fsync(self._stream.fileno())
        except (OSError, ValueError):
            self.stopped = True
            if self._cancel is not None:
                self._cancel.set()
            raise

    def close(self):
        with self._lock:
            try:
                self.stop("shutdown")
            finally:
                self._stream.close()

    def stop(self, reason):
        with self._lock:
            if not self.stopped:
                self.stopped = True
                self._stop_reason = reason
                if self._cancel is not None:
                    self._cancel.set()
                self._record("stop", reason=reason)
            return False

    def begin_case(self, case_id, cancelled):
        with self._lock:
            if self.stopped:
                return False
            if (self.phase == "P2") != (case_id is None):
                return self.stop("phase_mismatch")
            if case_id is not None and (not isinstance(case_id, str) or not case_id.startswith("CASE-")
                                        or len(case_id) != 8 or not case_id[5:].isascii()
                                        or not case_id[5:].isdigit() or case_id < "CASE-002"):
                return self.stop("invalid_case")
            if self._continuation is not None and self._cases:
                return self.stop("case_limit")
            key = len(self._cases) + 1 if case_id is None else case_id
            if key not in self._cases and len(self._cases) >= 2:
                return self.stop("case_limit")
            self.case = key
            self._cases.setdefault(key, Counter())
            self._cancel = cancelled if self.phase == "P2" else None
            self._record("case")
            return True

    def validation(self, *, trial, stage, result, category, code, reviewer, action, json_diagnostic=None):
        """Record only the pipeline's fixed identifiers, never the candidate or reviewer body."""
        with self._lock:
            if self._stream.closed:
                return
            if reviewer == "cancelled" and self._stop_reason in {
                "provider_error", "incomplete", "length", "refused", "content_filter", "interrupted",
            }:
                reviewer = "provider_error"
            details = {}
            if code == "invalid_json" and json_diagnostic is not None:
                details["json_diagnostic"] = json_diagnostic
            if self._continuation is not None and action in ("retry", "exhausted"):
                action = "stop"
            self._record("validation", trial=trial, stage=stage, result=result, category=category,
                         code=code, reviewer=reviewer, action=action, **details)
            if self._continuation is not None and result == "fail":
                self.stop("diagnostic_rejected")

    def started_case(self, case_id):
        with self._lock:
            self._record("started", case_id=case_id)
            if self._continuation is not None:
                self.stop("diagnostic_completed")

    def question(self):
        with self._lock:
            if self.stopped or self.phase != "P3" or self.case is None:
                return self.stop("phase_mismatch")
            counts = self._cases[self.case]
            if counts["questions"] >= 10:
                return self.stop("question_limit")
            counts["questions"] += 1
            self._record("question", number=counts["questions"])
            return True

    def authorize(self):
        """Commit permission immediately before ask_result, after session setup."""
        with self._lock:
            if self.stopped or self._stream.closed:
                return False
            if self._cancel is not None and self._cancel.is_set():
                return self.stop("cancelled")
            return True

    def _reserve(self, request, config, options):
        if self.stopped:
            return None
        if self._cancel is not None and self._cancel.is_set():
            return self.stop("cancelled")
        if (config is None or not config.allow_real_api or config.framework_provider != "openai"
                or config.model != MODEL):
            return self.stop("configuration")
        role = request.role
        limits = _ROLE_LIMITS[self.phase]
        if self.case is None or not isinstance(role, LLMRole) or role not in limits:
            return self.stop("phase_mismatch")
        counts = self._cases[self.case]
        if self._continuation is not None:
            if request.case_id != self._continuation.case_id:
                return self.stop("case_mismatch")
            limits = {LLMRole.SCENARIO_GENERATOR: self._continuation.generator_limit,
                      LLMRole.SCENARIO_REVIEWER: self._continuation.reviewer_limit}
        if self.calls >= self._limit or counts[role] >= limits[role]:
            return self.stop("call_limit")
        if self.phase == "P3" and role != LLMRole.DEDUCTION_ANALYZER and counts[role] >= counts["questions"]:
            return self.stop("question_limit")
        if role == LLMRole.SCENARIO_REVIEWER and counts[role] >= 3 * counts[LLMRole.SCENARIO_GENERATOR]:
            return self.stop("review_limit")
        if role is LLMRole.SCENARIO_GENERATOR:
            if getattr(config, "explicit_generator_model", False) is not True:
                return self.stop("configuration")
            try:
                options["structured_output"] = generation_output()
                estimate = generator_input(request.prompt, options["structured_output"])
            except (ValueError, OSError) as error:
                return self.stop("input_limit" if str(error) == "input_limit" else "invalid_schema")
        else:
            estimate = estimate_input(request.prompt)
        if estimate > _INPUT_LIMIT:
            return self.stop("input_limit")
        output = OUTPUT_LIMITS[role]
        # Reserve all three possible SDK attempts at the cache-write rate.
        reserved = 3 * (estimate * 125 + output * 500)
        if reserved > self.remaining:
            return self.stop("budget_limit")
        self.calls += 1
        counts[role] += 1
        self.remaining -= reserved
        trial = counts[LLMRole.SCENARIO_GENERATOR] if self.phase == "P2" else counts["questions"]
        if role == LLMRole.DEDUCTION_ANALYZER:
            trial = counts[role]
        details = dict(role=role.value, trial=trial, output_limit=output, input_estimate=estimate,
                       reserved_nano_usd=reserved, http_attempts=None, billed_usd=None)
        self._record("reserved", **details)
        return details

    def call(self, request, config, ask):
        with self._lock:
            options = {}
            details = self._reserve(request, config, options)
            if not details:
                return None
        started = monotonic()
        result = None
        reason = "provider_error"
        usage = None
        try:
            if not self.authorize():
                return None
            result = ask(request, max_output_tokens=details["output_limit"], **options)
            usage = getattr(result, "usage", None)
            finish = getattr(result, "finish_reason", None)
            if finish in ("length", "refused", "content_filter", "interrupted"):
                reason = finish
            elif (finish == "stop" and result.is_completed and isinstance(result.text, str)
                  and result.text.strip()):
                reason = "stop"
            elif finish != "error":
                reason = "incomplete"
        except Exception:
            reason = "provider_error"
        input_tokens = _usage(getattr(usage, "input_tokens", None))
        output_tokens = _usage(getattr(usage, "output_tokens", None))
        if reason == "stop" and input_tokens is not None and input_tokens > _INPUT_LIMIT:
            reason = "input_limit"
        if reason == "stop" and output_tokens is not None and output_tokens > details["output_limit"]:
            reason = "output_limit"
        with self._lock:
            if self._stream.closed:
                return None
            if self.stopped or self._cancel is not None and self._cancel.is_set():
                reason = "cancelled"
            self._record("finished", **details, elapsed_ms=round((monotonic() - started) * 1000),
                         reason=reason, input_tokens=input_tokens, output_tokens=output_tokens)
            if reason != "stop":
                self.stop(reason)
                return None
            return result
