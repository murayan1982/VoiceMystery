"""Serve the local game session over UTF-8 JSON Lines."""

import base64
from dataclasses import dataclass, field
import json
import os
import re
from contextlib import nullcontext
from pathlib import Path
from queue import Full, Queue
import sys
from threading import Event, Thread

_ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(_ROOT))

from game.game_session import GameSessionError, GameSessionManager
from game.investigation_context import PreparedInvestigation, finalize_reply_text
from game.scenario_generation import ScenarioGenerationError, ScenarioGenerationRequest
from game.scenario_schema import ScenarioSchemaError
from game.scenario_validation import ScenarioValidationError
from bridge.config import ConfigurationError, load_config
from bridge.live_stt import configured_stt
from bridge.live_tts import configured_tts, tts_configured
from bridge.deduction_analysis import DeductionAnalysisError, valid_answers
from bridge.text_conversation import FrameworkTextProvider, TextConversation, TextConversationError, valid_question

from bridge.provider_contract import FakeAudioRef, Mp3Audio, ResultStatus
from bridge.trial_control import TrialControl
from bridge.voice_audio import MAX_FRAMES, RecordingStore, validate_recording, valid_mp3
from bridge.voice_processing import VoiceProcessor

_MAX_WAV_BYTES = MAX_FRAMES * 2 + 4096
_MAX_BASE64 = 4 * ((_MAX_WAV_BYTES + 2) // 3)
_MAX_LINE = _MAX_BASE64 + 4096
_AUDIO_SHUTDOWN_TIMEOUT_SECONDS = 1.5

_SCENARIO = _ROOT / "scenarios" / "fixed" / "case_001.json"
_VERSION = 1
_KEYS = {"protocol_version", "request_id", "session_id", "expected_state_version", "command", "payload"}
_STARTS = {"new_generated_game", "load_generated_game"}
_START_CONTROLS = {"cancel_game_start", "acknowledge_fallback"}
_NOTICE_TIMEOUT = 30
_COMMANDS = _STARTS | _START_CONTROLS | {"get_hint", "new_game", "start_investigation", "investigate", "commit_turn", "cancel_turn",
             "get_state", "get_history", "start_deduction", "return_to_investigation", "close_game", "shutdown",
             "evaluate_deduction", "cancel_deduction", "commit_deduction", "cancel_generation", "transcribe", "synthesize",
             "voice_status"}
_UNRESOLVED_CONFIG = object()
_GENERATION_COMMANDS = {"investigate", "evaluate_deduction", "transcribe", "synthesize"}


class _JSONObject(dict):
    def __init__(self, pairs):
        super().__init__()
        self.duplicates = set()
        for key, value in pairs:
            if key in self:
                self.duplicates.add(key)
            self[key] = value


def _identifier(value):
    return isinstance(value, str) and bool(value) and not any(0xD800 <= ord(c) <= 0xDFFF for c in value)


def _response(request_id, status, payload, session_id=None, state_version=None):
    return {
        "protocol_version": _VERSION,
        "request_id": request_id,
        "session_id": session_id,
        "status": status,
        "state_version": state_version,
        "payload": payload,
    }


def _error(request_id, code):
    return _response(request_id, "error", {"code": code}), False


@dataclass(frozen=True, slots=True)
class _Generation:
    request_id: str
    session_id: str
    version: int
    command: str
    cancelled: Event = field(default_factory=Event)
    audio: object | None = None
    turn: int | None = None


@dataclass(slots=True)
class _Start:
    request_id: str
    cancelled: Event = field(default_factory=Event)
    answered: Event = field(default_factory=Event)
    awaiting_notice: bool = False
    displayed: bool = False

    def notify(self, events, code, text):
        # Only the controller writes to stdout. Wait outside the session lock.
        events.put(("notice", (self, code, text)))
        return self.answered.wait(_NOTICE_TIMEOUT) and self.displayed and not self.cancelled.is_set()

    def cancel(self):
        self.cancelled.set()
        self.answered.set()


def _valid_start(command, request_id, payload):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", request_id):
        return False
    if command == "new_generated_game":
        conditions = payload.get("conditions")
        if payload.keys() != {"conditions"} or not isinstance(conditions, _JSONObject) or conditions.duplicates:
            return False
        try:
            ScenarioGenerationRequest(request_id, "CASE-002", conditions)
        except ScenarioGenerationError:
            return False
        return True
    if command == "load_generated_game":
        case_id = payload.get("case_id")
        return (payload.keys() == {"case_id"} and isinstance(case_id, str)
                and re.fullmatch(r"CASE-[0-9]{3}", case_id) and case_id >= "CASE-002")
    keys = {"target_request_id"}
    if command == "acknowledge_fallback":
        keys.add("displayed")
        if type(payload.get("displayed")) is not bool:
            return False
    target = payload.get("target_request_id")
    return (payload.keys() == keys and isinstance(target, str)
            and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", target))


def _handle(controller, line):
    response, shutdown = _dispatch(controller, line)
    start = controller.start
    if (start is not None and start.awaiting_notice and response is not None
            and response["status"] == "error"):
        # Fail closed on malformed, stale or ambiguous acknowledgement.
        start.awaiting_notice = False
        start.answered.set()
    return response, shutdown


def _dispatch(controller, line):
    manager = controller.manager
    try:
        data = json.loads(line.decode("utf-8"), object_pairs_hook=_JSONObject)
    except (ValueError, RecursionError):
        return _error(None, "invalid_request")
    if not isinstance(data, _JSONObject):
        return _error(None, "invalid_request")

    request_id = data.get("request_id")
    if "request_id" in data.duplicates or not _identifier(request_id):
        request_id = None
    if data.keys() != _KEYS or data.duplicates or request_id is None:
        return _error(request_id, "invalid_request")

    version = data["protocol_version"]
    command = data["command"]
    payload = data["payload"]
    session_id = data["session_id"]
    expected = data["expected_state_version"]
    if (type(version) is not int or not isinstance(command, str)
            or not isinstance(payload, _JSONObject) or payload.duplicates
            or (session_id is not None and not _identifier(session_id))
            or (expected is not None and type(expected) is not int)):
        return _error(request_id, "invalid_request")
    if command in _STARTS | _START_CONTROLS:
        if not _valid_start(command, request_id, payload):
            return _error(request_id, "invalid_request")
    elif command == "investigate":
        if payload.keys() != {"text"} or not valid_question(payload["text"]):
            return _error(request_id, "invalid_request")
    elif command == "synthesize":
        if payload.keys() != {"turn"} or type(payload["turn"]) is not int or payload["turn"] <= 0:
            return _error(request_id, "invalid_request")
    elif command == "transcribe":
        if (payload.keys() != {"wav_base64"} or not isinstance(payload["wav_base64"], str)
                or not 0 < len(payload["wav_base64"]) <= _MAX_BASE64):
            return _error(request_id, "invalid_request")
    elif command == "get_state":
        if payload and (payload.keys() != {"recover"} or payload["recover"] is not True):
            return _error(request_id, "invalid_request")
    elif command == "cancel_generation":
        if payload.keys() != {"target_request_id"} or not _identifier(payload["target_request_id"]):
            return _error(request_id, "invalid_request")
    elif command == "get_history":
        if payload.keys() != {"before_turn"}:
            return _error(request_id, "invalid_request")
    elif command == "evaluate_deduction":
        if not valid_answers(payload):
            return _error(request_id, "invalid_request")
    elif command in ("commit_turn", "cancel_turn", "commit_deduction", "cancel_deduction"):
        if payload.keys() != {"proposal_id"} or not _identifier(payload["proposal_id"]):
            return _error(request_id, "invalid_request")
    elif payload:
        return _error(request_id, "invalid_request")
    if version != _VERSION:
        return _error(request_id, "unsupported_protocol")
    if command not in _COMMANDS:
        return _error(request_id, "unknown_command")

    if command in _STARTS | _START_CONTROLS | {"new_game", "shutdown", "voice_status"}:
        if session_id is not None or expected is not None:
            return _error(request_id, "invalid_request")
    elif session_id is None or (expected is None) != (command == "get_state"):
        return _error(request_id, "invalid_request")

    try:
        if request_id in controller.start_ids or request_id in controller.generation_ids:
            return _error(request_id, "request_conflict")
        if command not in ("commit_turn", "commit_deduction"):
            manager.reject_committed_request_reuse(request_id)
        if command == "shutdown":
            return _response(request_id, "ok", {}), True
        if command in _START_CONTROLS:
            controller.start_ids.add(request_id)
            controller.control_start(command, payload)
            return _response(request_id, "ok", {}), False
        if controller.start is not None:
            if command in _STARTS:
                controller.start_ids.add(request_id)
            return _error(request_id, "generation_busy")
        if controller.trial is not None:
            if command in ("new_game", "transcribe", "synthesize"):
                return _error(request_id, "invalid_request")
            if controller.trial.stopped and command in _STARTS | _GENERATION_COMMANDS:
                return _error(request_id, "cancelled")
            if command in _GENERATION_COMMANDS and controller.trial.phase != "P3":
                return _error(request_id, "invalid_request")
        if command in _STARTS:
            return controller.start_game(request_id, command, payload), False
        if command == "get_hint":
            if controller.active is not None:
                return _error(request_id, "proposal_pending")
            hint = manager.get_hint(session_id, expected)
            return _response(request_id, "ok", hint, session_id, expected), False
        if command == "voice_status":
            return _response(request_id, "ok", _voice_status(controller)), False
        if command == "get_history":
            history = manager.get_history(session_id, expected, payload["before_turn"])
            return _response(request_id, "ok", history, session_id, expected), False
        if command in _GENERATION_COMMANDS:
            return controller.start_generation(request_id, session_id, expected, command, payload), False
        if command == "cancel_generation":
            controller.cancel_generation(session_id, expected, payload["target_request_id"])
            return _response(request_id, "ok", {}, session_id, expected), False
        if command == "get_state" and payload:
            recovery = manager.recovery_state(session_id)
            return _response(request_id, "ok", recovery, session_id, recovery["state"]["state_version"]), False
        if command in ("commit_turn", "commit_deduction"):
            commit = manager.commit_turn if command == "commit_turn" else manager.commit_deduction
            result = commit(session_id, expected, payload["proposal_id"], request_id)
            state = result["state"]
            return _response(request_id, "ok", result, state["session_id"], state["state_version"]), False
        if command == "cancel_turn":
            manager.cancel_turn(session_id, expected, payload["proposal_id"])
            return _response(request_id, "ok", {}, session_id, expected), False
        if command == "new_game":
            state = manager.new_game(_SCENARIO)
        elif command == "get_state":
            state = manager.get_state(session_id)
        elif command == "start_investigation":
            state = manager.start_investigation(session_id, expected)
        elif command == "start_deduction":
            state = manager.start_deduction(session_id, expected)
        elif command == "return_to_investigation":
            state = manager.return_to_investigation(session_id, expected)
        elif command == "cancel_deduction":
            state = manager.cancel_deduction(session_id, expected, payload["proposal_id"])
        else:
            state = manager.close_game(session_id, expected)
    except (ScenarioSchemaError, ScenarioValidationError):
        return _error(request_id, "scenario_invalid")
    except (GameSessionError, TextConversationError, DeductionAnalysisError) as error:
        return _error(request_id, error.code)
    except Exception:
        return _error(request_id, "internal_error")
    if command == "start_deduction" and controller.active is not None and controller.active.command == "synthesize":
        controller.invalidate_generation()
    if command in ("new_game", "close_game", "return_to_investigation"):
        controller.invalidate_generation()
        if command != "return_to_investigation":
            controller.generation_ids.clear()
    return _response(request_id, "ok", state, state["session_id"], state["state_version"]), False


def _voice_status(controller):
    """Report only allowlisted labels and status codes, without opening a provider."""
    if getattr(controller, "trial", None) is not None:
        return {kind: {"provider": provider, "settings": "not_configured", "availability": "execution_disabled"}
                for kind, provider in (("stt", "openai"), ("tts", "elevenlabs"))}
    config = getattr(controller, "voice_config", _UNRESOLVED_CONFIG)
    if config is _UNRESOLVED_CONFIG:
        try:
            config = load_config()
        except ConfigurationError:
            config = None
    if config is None:
        return {
            "stt": {"provider": "openai", "settings": "configuration_error", "availability": "configuration_error"},
            "tts": {"provider": "unknown", "settings": "configuration_error", "availability": "configuration_error"},
        }

    live_stt = getattr(controller, "live_stt", False)
    live_tts = getattr(controller, "live_tts", False)

    def status(provider, configured, enabled, test_connected, connected=False):
        if test_connected:
            availability = "test_available"
        elif provider == "unknown":
            availability = "unsupported_provider"
        elif not configured:
            availability = "not_configured"
        elif not enabled:
            availability = "execution_disabled"
        elif connected:
            availability = "available"
        else:
            availability = "not_connected"
        return {"provider": provider, "settings": "configured" if configured else "not_configured",
                "availability": availability}

    tts_provider = ("elevenlabs" if config.framework_voice_output_provider.strip().lower() == "elevenlabs"
                    else "unknown")
    return {
        "stt": status("openai", bool(config.get_secret("OPENAI_API_KEY").strip()), config.allow_real_api,
                      getattr(controller, "test_voice", False), live_stt),
        "tts": status(tts_provider, tts_configured(config), config.allow_real_tts,
                      controller.voice is not None and controller.resolve_test_audio is not None, live_tts),
    }


class _Controller:
    """Own session state and IPC output on one thread."""

    def __init__(self, conversation, events, voice=None, resolve_test_audio=None, *,
                 voice_config=_UNRESOLVED_CONFIG, live_stt=False, live_tts=False,
                 store=None, open_provider=None, trial=None):
        self.trial = trial
        self.manager = GameSessionManager(store=store)
        self.open_provider = open_provider
        self.start = None
        self.start_ids = set()
        self.conversation = conversation
        self.voice = voice
        self.resolve_test_audio = resolve_test_audio
        self.voice_config = voice_config
        self.live_stt = live_stt
        self.live_tts = live_tts
        self.test_voice = voice is not None and not (live_stt or live_tts)
        self.active = None
        self.generation_ids = set()
        self.cancelled_response = None
        self.events = events
        self.jobs = Queue(maxsize=1)
        self.stopping = Event()
        self.worker = Thread(target=self.run_worker, daemon=True)
        self.worker.start()

    def start_game(self, request_id, command, payload):
        if self.active is not None:
            return _error(request_id, "generation_busy")[0]
        if self.trial is not None and self.trial.phase == "P2":
            if command != "new_generated_game" or payload["conditions"]:
                self.trial.stop("invalid_trial_conditions")
                return _error(request_id, "cancelled")[0]
        self.start_ids.add(request_id)
        start = _Start(request_id)
        if command == "new_generated_game":
            provider = self.open_provider
            if provider is None:
                config = self.voice_config
                if (config is None or config is _UNRESOLVED_CONFIG or not config.allow_real_api
                        or os.environ.get("VOICEMYSTERY_ALLOW_REAL_API") == "0"):
                    return _error(request_id, "generation_disabled")[0]
                provider = lambda: nullcontext(FrameworkTextProvider(config=config, trial=self.trial))

            def notify(code, text):
                if self.trial is not None:
                    return self.trial.stop("generation_exhausted")
                return start.notify(self.events, code, text)

            def work():
                # Only the verified continuation selects the method. IPC payloads cannot enable it.
                method = self.trial.generation_method if self.trial is not None else None
                return self.manager.new_generated_game(
                    request_id, payload["conditions"], provider, notify, cancelled=start.cancelled,
                    observe=self.trial.validation if self.trial is not None else None,
                    method=method, control=self.trial if method is not None else None,
                )
        else:
            def work():
                return self.manager.load_generated_game(payload["case_id"], cancelled=start.cancelled)
        if self.trial is not None and not self.trial.begin_case(payload.get("case_id"), start.cancelled):
            return _error(request_id, "cancelled")[0]
        try:
            self.jobs.put_nowait((start, command, work))
        except Full:
            return _error(request_id, "generation_busy")[0]
        self.start = start
        return None

    def control_start(self, command, payload):
        start = self.start
        if start is None or start.request_id != payload["target_request_id"]:
            raise GameSessionError("request_conflict")
        if command == "cancel_game_start":
            if start.cancelled.is_set():
                raise GameSessionError("request_conflict")
            start.cancel()
            if self.trial is not None:
                self.trial.stop("cancelled")
        else:
            if not start.awaiting_notice or start.answered.is_set():
                raise GameSessionError("request_conflict")
            start.awaiting_notice = False
            start.displayed = payload["displayed"]
            start.answered.set()

    def notice(self, start, code, text):
        if start is self.start and not start.answered.is_set():
            start.awaiting_notice = True
            return _response(start.request_id, "fallback", {"code": code, "text": text})

    def start_generation(self, request_id, session_id, version, command, payload):
        if self.active is not None:
            if (self.active.command == "synthesize" and command in ("investigate", "transcribe")
                    and (session_id, version) == (self.active.session_id, self.active.version)):
                self.invalidate_generation()
            else:
                raise GameSessionError("proposal_pending")
        audio = None
        turn = None
        if command == "synthesize":
            turn = payload["turn"]
            reply = self.manager.confirmed_reply(session_id, version, turn)
            if not self.live_tts and (not self.test_voice or self.resolve_test_audio is None):
                return _error(request_id, "tts_unavailable")[0]
            audio = self.voice.synthesize(reply)
            generation = _Generation(request_id, session_id, version, command, audio=audio, turn=turn)
            self.active = generation
            self.generation_ids.add(request_id)
            Thread(target=self._await_speech, args=(generation,), daemon=True).start()
            return None
        if command == "transcribe":
            self.manager.investigation_input(session_id, version)
            try:
                wav = base64.b64decode(payload["wav_base64"], validate=True)
                if len(wav) > _MAX_WAV_BYTES:
                    raise ValueError
                validate_recording(wav)
            except ValueError:
                return _error(request_id, "invalid_audio")[0]
            if not (self.test_voice or self.live_stt):
                return _error(request_id, "stt_unavailable")[0]
            audio = self.voice.transcribe(wav)
            work = audio.result
        elif command == "investigate":
            snapshot, vocabulary = self.manager.investigation_input(session_id, version)
            if self.trial is not None and not self.trial.question():
                return _error(request_id, "cancelled")[0]
            question, conversation = payload["text"], self.conversation

            def work():
                refusal = conversation.refusal_for(question)
                analysis = None if refusal is not None else conversation.analyze_intents(
                    snapshot, question, vocabulary,
                )
                return snapshot, question, refusal, analysis
        else:
            work = self.manager.deduction_work(session_id, version, payload, self.conversation)
        generation = _Generation(request_id, session_id, version, command, audio=audio)
        try:
            self.jobs.put_nowait((generation, command, work))
        except Full:
            if audio is not None:
                audio.cancel()
            return _error(request_id, "generation_busy")[0]
        self.active = generation
        self.generation_ids.add(request_id)
        return None

    def _await_speech(self, generation):
        # Waiting and resolving fixture audio must not block the session controller.
        try:
            result = generation.audio.result()
            if result.status is not ResultStatus.SUCCESS:
                code = {
                    ResultStatus.CANCELLED: "cancelled",
                    ResultStatus.TIMEOUT: "tts_timeout",
                    ResultStatus.PROVIDER_ERROR: "tts_failed",
                }[result.status]
                self.events.put(("completion", (generation, "synthesize", None, code)))
                return
            if (not self.voice.is_current(result.request_id) or result.request_id != generation.audio.request_id
                    or generation.cancelled.is_set()):
                raise GameSessionError("cancelled")
            if self.live_tts and isinstance(result.value, Mp3Audio) and valid_mp3(result.value.data):
                field, data = "mp3_base64", result.value.data
            elif self.resolve_test_audio is not None and isinstance(result.value, FakeAudioRef):
                data = self.resolve_test_audio(result.value)
                if not isinstance(data, bytes) or len(data) > _MAX_WAV_BYTES:
                    raise ValueError
                validate_recording(data)
                field = "wav_base64"
            else:
                self.events.put(("completion", (generation, "synthesize", None, "tts_unavailable")))
                return
            payload = {"turn": generation.turn, field: base64.b64encode(data).decode("ascii")}
            self.events.put(("completion", (generation, "synthesize", payload, None)))
        except GameSessionError as error:
            self.events.put(("completion", (generation, "synthesize", None, error.code)))
        except Exception:
            self.events.put(("completion", (generation, "synthesize", None, "tts_failed")))

    def run_worker(self):
        # Run provider calls serially even if an outstanding call cannot be physically interrupted.
        while not self.stopping.is_set():
            job = self.jobs.get()
            if job is None:
                return
            generation, stage, work = job
            result, code = None, None
            try:
                if generation.cancelled.is_set():
                    raise GameSessionError("cancelled")
                result = work()
            except ScenarioGenerationError as error:
                code = error.code if error.code in ("cancelled", "stored_scenario_invalid") else "scenario_invalid"
            except (TextConversationError, DeductionAnalysisError, GameSessionError) as error:
                code = error.code
            except Exception:
                code = "internal_error"
            self.events.put(("completion", (generation, stage, result, code)))

    def stop(self):
        if self.start is not None:
            self.start.cancel()
        self.invalidate_generation()
        self.stopping.set()
        try:
            self.jobs.put_nowait(None)
        except Full:
            pass
        return not (self.live_stt or self.live_tts) or self.voice.stop_audio(timeout=_AUDIO_SHUTDOWN_TIMEOUT_SECONDS)

    def cancel_generation(self, session_id, version, request_id):
        state = self.manager.get_state(session_id)
        if state["state_version"] != version:
            raise GameSessionError("state_conflict")
        active = self.active
        if (active is None or active.request_id != request_id or
                active.session_id != session_id or active.version != version):
            raise GameSessionError("proposal_mismatch")
        if self.trial is not None:
            # Acknowledge cancellation now, but let the worker deliver the terminal response.
            if active.cancelled.is_set():
                raise GameSessionError("proposal_mismatch")
            active.cancelled.set()
            self.trial.stop("cancelled")
            return
        self.invalidate_generation()

    def invalidate_generation(self):
        if self.active is not None:
            active, self.active = self.active, None
            active.cancelled.set()
            if self.trial is not None:
                self.trial.stop("cancelled")
            if active.audio is not None:
                active.audio.cancel()
            self.cancelled_response = _error(active.request_id, "cancelled")[0]

    def complete(self, generation, stage, value, code):
        if self.trial is not None and code is not None:
            self.trial.stop("cancelled" if code == "cancelled" else "operation_failed")
        if isinstance(generation, _Start):
            if generation is not self.start:
                return None
            self.start = None
            if code is not None:
                if code == "fallback_notification_failed" and generation.cancelled.is_set():
                    code = "cancelled"
                return _error(generation.request_id, code)[0]
            # A cancel receipt can race a committed start. Only the manager's
            # terminal result determines whether the new session is visible.
            self.generation_ids.clear()
            if self.trial is not None:
                self.trial.started_case(value["scenario_id"])
            return _response(generation.request_id, "ok", value, value["session_id"], value["state_version"])
        if generation is not self.active:
            return None
        if generation.cancelled.is_set():
            if self.trial is not None:
                self.active = None
                return _error(generation.request_id, "cancelled")[0]
            return None
        self.active = None
        request_id, session_id, version = generation.request_id, generation.session_id, generation.version
        try:
            state = self.manager.get_state(session_id)
            if state["state_version"] != version:
                raise GameSessionError("state_conflict")
            if code is not None:
                return _error(request_id, code)[0]
            if stage == "synthesize":
                if state["phase"] != "INVESTIGATING" or not 1 <= generation.turn <= state["turn_count"]:
                    return _error(request_id, "state_conflict")[0]
                return _response(request_id, "ok", value, session_id, version)
            if stage == "transcribe":
                if (value.request_id != generation.audio.request_id
                        or not self.voice.is_current(value.request_id)):
                    return _error(request_id, "cancelled")[0]
                if value.status is not ResultStatus.SUCCESS:
                    return _error(request_id, {
                        ResultStatus.CANCELLED: "cancelled",
                        ResultStatus.TIMEOUT: "stt_timeout",
                        ResultStatus.PROVIDER_ERROR: "stt_failed",
                    }[value.status])[0]
                if not valid_question(value.value) or any(
                    (ord(char) < 0x20 and char not in "\t\n\r") or char in "\ufffe\uffff"
                    for char in value.value
                ):
                    return _error(request_id, "stt_failed")[0]
                return _response(request_id, "ok", {"transcript": value.value.strip()}, session_id, version)
            if stage == "investigate":
                snapshot, question, refusal, analysis = value
                if analysis is not None:
                    # Resolve disclosure on the state owner before passing allowed material to the worker.
                    candidates, evidence = self.manager.investigation_materials(session_id, version, analysis.intent_ids)
                    conversation = self.conversation

                    def reply_work():
                        selection = conversation.reply_with_materials(snapshot, question, evidence)
                        return PreparedInvestigation(
                            session_id, version, question, finalize_reply_text(evidence, selection),
                            candidates, analysis.interaction_style,
                        )

                    self.jobs.put_nowait((generation, "reply", reply_work))
                    self.active = generation
                    return None
                value = PreparedInvestigation(session_id, version, question, refusal, ())
            if generation.command == "investigate":
                proposal_id = self.manager.accept_turn(value)
                return _response(request_id, "proposed", {"proposal_id": proposal_id}, session_id, version)
            result = self.manager.accept_deduction(session_id, version, value)
            return _response(request_id, "ok", result, session_id, result["state"]["state_version"])
        except GameSessionError as error:
            if self.trial is not None:
                self.trial.stop("operation_failed")
            return _error(request_id, error.code)[0]
        except Exception:
            if self.trial is not None:
                self.trial.stop("operation_failed")
            return _error(request_id, "internal_error")[0]


def _read_requests(events):
    # Raw reads avoid holding CPython's buffered stdin lock during a shutdown with stdin still open.
    pending = bytearray()
    oversized = False
    try:
        while chunk := os.read(sys.stdin.fileno(), 65536):
            parts = chunk.split(b"\n")
            for index, part in enumerate(parts):
                if not oversized and len(pending) + len(part) > _MAX_LINE:
                    pending.clear()
                    oversized = True
                if not oversized:
                    pending.extend(part)
                if index < len(parts) - 1:
                    events.put(("request", bytes(pending)))
                    pending.clear()
                    oversized = False
        if pending or oversized:
            events.put(("request", bytes(pending)))
    except OSError:
        pass
    finally:
        events.put(("eof", None))


def _write_response(output, response):
    encoded = json.dumps(response, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    output.write(encoded + b"\n")
    output.flush()


def main(conversation=None, *, voice=None, resolve_test_audio=None, store=None, open_provider=None,
         continuation=None):
    # The framework can redirect process-wide stdout while the controller is sending.
    output = sys.stdout.buffer
    try:
        config = load_config()
    except ConfigurationError:
        config = None
    try:
        trial = TrialControl.from_environment(os.environ, config, continuation=continuation)
    except (ValueError, OSError):
        return 1
    if trial is not None and any(value is not None for value in (conversation, open_provider, voice)):
        trial.stop("configuration")
        trial.close()
        return 1
    if conversation is None:
        provider = FrameworkTextProvider() if trial is None else FrameworkTextProvider(config=config, trial=trial)
        conversation = TextConversation(provider)
    stt = tts = None
    if trial is None and voice is None and config is not None:
        recordings = RecordingStore()
        stt = configured_stt(config, recordings)
        tts = configured_tts(config)
        if stt is not None or tts is not None:
            providers = tuple(provider.stop for provider in (stt, tts) if provider is not None)
            voice = VoiceProcessor(stt, tts, recordings=recordings, stop_providers=providers)
    events = Queue()
    controller = _Controller(conversation, events, voice, resolve_test_audio,
                             store=store, open_provider=open_provider, voice_config=config, trial=trial,
                             live_stt=stt is not None, live_tts=tts is not None)
    Thread(target=_read_requests, args=(events,), daemon=True).start()
    exit_code = 0
    try:
        while True:
            event, value = events.get()
            if event == "eof":
                break
            shutdown = False
            if event == "request":
                response, shutdown = _handle(controller, value)
            elif event == "notice":
                response = controller.notice(*value)
            else:
                response = controller.complete(*value)
            if response is not None:
                _write_response(output, response)
            if controller.cancelled_response is not None:
                _write_response(output, controller.cancelled_response)
                controller.cancelled_response = None
            if shutdown:
                break
    except OSError:
        exit_code = 1
    finally:
        if not controller.stop():
            exit_code = 1
        if trial is not None:
            trial.close()
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
