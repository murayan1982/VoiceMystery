"""Serve the local game session over UTF-8 JSON Lines."""

import json
from pathlib import Path
import sys

_ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(_ROOT))

from game.game_session import GameSessionError, GameSessionManager
from game.scenario_schema import ScenarioSchemaError
from game.scenario_validation import ScenarioValidationError
from bridge.text_conversation import FrameworkTextProvider, TextConversation, TextConversationError, valid_question

_SCENARIO = _ROOT / "scenarios" / "fixed" / "case_001.json"
_VERSION = 1
_KEYS = {"protocol_version", "request_id", "session_id", "expected_state_version", "command", "payload"}
_COMMANDS = {"new_game", "start_investigation", "investigate", "get_state", "get_history", "close_game", "shutdown"}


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


def _handle(manager, line, conversation):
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
    if command == "investigate":
        if payload.keys() != {"text"} or not valid_question(payload["text"]):
            return _error(request_id, "invalid_request")
    elif command == "get_history":
        if payload.keys() != {"before_turn"}:
            return _error(request_id, "invalid_request")
    elif payload:
        return _error(request_id, "invalid_request")
    if version != _VERSION:
        return _error(request_id, "unsupported_protocol")
    if command not in _COMMANDS:
        return _error(request_id, "unknown_command")

    if command in ("new_game", "shutdown"):
        if session_id is not None or expected is not None:
            return _error(request_id, "invalid_request")
    elif session_id is None or (expected is None) != (command == "get_state"):
        return _error(request_id, "invalid_request")

    if command == "shutdown":
        return _response(request_id, "ok", {}), True
    try:
        if command == "get_history":
            history = manager.get_history(session_id, expected, payload["before_turn"])
            return _response(request_id, "ok", history, session_id, expected), False
        if command == "investigate":
            def respond(snapshot, question):
                return conversation.respond(snapshot, question, intent_vocabulary=manager.get_intent_vocabulary(session_id))

            state, reply = manager.investigate(session_id, expected, payload["text"], respond)
            return _response(request_id, "ok", {"state": state, "reply_text": reply},
                             state["session_id"], state["state_version"]), False
        if command == "new_game":
            state = manager.new_game(_SCENARIO)
        elif command == "get_state":
            state = manager.get_state(session_id)
        elif command == "start_investigation":
            state = manager.start_investigation(session_id, expected)
        else:
            state = manager.close_game(session_id, expected)
    except (ScenarioSchemaError, ScenarioValidationError):
        return _error(request_id, "scenario_invalid")
    except (GameSessionError, TextConversationError) as error:
        return _error(request_id, error.code)
    except Exception:
        return _error(request_id, "internal_error")
    return _response(request_id, "ok", state, state["session_id"], state["state_version"]), False


def main(conversation=None):
    manager = GameSessionManager()
    if conversation is None:
        conversation = TextConversation(FrameworkTextProvider())
    try:
        for line in sys.stdin.buffer:
            response, shutdown = _handle(manager, line, conversation)
            encoded = json.dumps(response, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            sys.stdout.buffer.write(encoded + b"\n")
            sys.stdout.buffer.flush()
            if shutdown:
                break
    except OSError:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
