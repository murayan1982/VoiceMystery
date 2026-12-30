"""Exercise the real JSON Lines bridge through the active Python executable."""

import json
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
import unittest
from uuid import uuid4

from game.investigation_context import INSUFFICIENT_MATERIALS_REPLY

_ROOT = Path(__file__).resolve().parents[2]
_BRIDGE = _ROOT / "bridge" / "session_ipc.py"
_ENVELOPE = {"protocol_version", "request_id", "session_id", "status", "state_version", "payload"}
_PUBLIC = {
    "session_id", "scenario_id", "phase", "state_version", "turn_count", "title", "public_overview",
    "location", "background_asset_id", "expression_id", "character", "clues",
}
_CASE = json.loads((_ROOT / "scenarios" / "fixed" / "case_001.json").read_text(encoding="utf-8"))
_LOCK_FACT = _CASE["facts"][1]["canonical_text"]
_FAKE_WORKER = """
import sys
sys.path.insert(0, sys.argv[1])
from bridge import session_ipc
from bridge.provider_contract import LLMRole, ResultStatus
from bridge.text_conversation import TextConversation
from tests.fakes.fake_llm import FakeLLM
from tests.fakes.scripted_response import ScriptedResponse
intent = ScriptedResponse(ResultStatus.SUCCESS,
    '{"intent_ids":[],"referenced_clue_ids":[],"interaction_style":"neutral","confidence":0}')
provider = FakeLLM({LLMRole.INTENT_ANALYZER: [intent] * 3, LLMRole.CHARACTER_RESPONDER: [
    ScriptedResponse(ResultStatus.SUCCESS, '{"mode":"cite","used_fact_ids":["FT-002"],"used_testimony_ids":[]}'),
    ScriptedResponse(ResultStatus.SUCCESS, '{"reply_text":"a","reply_text":"b"}'),
    ScriptedResponse(ResultStatus.PROVIDER_ERROR),
]})
raise SystemExit(session_ipc.main(TextConversation(provider)))
"""
_HISTORY_WORKER = """
import json
import sys
sys.path.insert(0, sys.argv[1])
from bridge import session_ipc
from bridge.provider_contract import LLMRole, ResultStatus
from bridge.text_conversation import TextConversation
from tests.fakes.fake_llm import FakeLLM
from tests.fakes.scripted_response import ScriptedResponse
role = LLMRole.CHARACTER_RESPONDER
analyzer = FakeLLM({LLMRole.INTENT_ANALYZER: [ScriptedResponse(ResultStatus.SUCCESS,
    '{"intent_ids":[],"referenced_clue_ids":[],"interaction_style":"neutral","confidence":0}')] * 50})
normal = FakeLLM({role: [
    ScriptedResponse(ResultStatus.SUCCESS, json.dumps(dict(
        mode='cite' if number % 2 else 'insufficient',
        used_fact_ids=['FT-002'] if number % 2 else [], used_testimony_ids=[]),
    )) for number in range(1, 46)
]})
failures = FakeLLM({role: [
    ScriptedResponse(ResultStatus.PROVIDER_ERROR),
    ScriptedResponse(ResultStatus.SUCCESS, 'a rejected answer'),
]})
class Provider:
    def generate(self, request):
        if request.role is LLMRole.INTENT_ANALYZER:
            return analyzer.generate(request)
        question = json.loads(request.prompt)['question']
        return (failures if question.startswith('検証用失敗') else normal).generate(request)
raise SystemExit(session_ipc.main(TextConversation(Provider())))
"""
_TURN_WORKER = """
import json
import sys
sys.path.insert(0, sys.argv[1])
from bridge import session_ipc
from bridge.provider_contract import LLMRole, ResultStatus
from bridge.text_conversation import TextConversation
from tests.fakes.fake_llm import FakeLLM
from tests.fakes.scripted_response import ScriptedResponse
class Provider:
    def generate(self, request):
        context = json.loads(request.prompt)
        question = context['question']
        if request.role is LLMRole.INTENT_ANALYZER:
            intents = [intent for term, intent in (
                ('鍵', 'ask_key'), ('アリバイ', 'ask_alibi'), ('売却', 'ask_sale'),
            ) if term in question]
            raw = json.dumps(dict(intent_ids=intents, referenced_clue_ids=[], interaction_style='neutral', confidence=1))
        else:
            value = dict(mode='cite', used_fact_ids=['FT-002'], used_testimony_ids=[])
            if '不正事実' in question:
                value['used_fact_ids'] = ['FT-007']
            if '不正証言' in question:
                value['used_testimony_ids'] = ['TS-003']
            if '不正モード' in question:
                value['mode'] = 'happy'
            if '余分なキー' in question:
                value['clues'] = ['CL-005']
            raw = 'not JSON' if '不正JSON' in question else json.dumps(value)
        fake = FakeLLM({request.role: [ScriptedResponse(ResultStatus.SUCCESS, raw)]})
        return fake.generate(request)
raise SystemExit(session_ipc.main(TextConversation(Provider())))
"""
_INTENT_WORKER = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from bridge import session_ipc
from bridge.provider_contract import LLMRole, ProviderResult, ResultStatus
from bridge.text_conversation import TextConversation
from tests.fakes.fake_llm import FakeLLM
from tests.fakes.scripted_response import ScriptedResponse
analyzer = LLMRole.INTENT_ANALYZER
responder = LLMRole.CHARACTER_RESPONDER
provider = FakeLLM({
    analyzer: [
        ScriptedResponse(ResultStatus.SUCCESS,
            '{"intent_ids":["ask_library"],"referenced_clue_ids":["CL-001"],"interaction_style":"neutral","confidence":0}'),
        ScriptedResponse(ResultStatus.SUCCESS,
            '{"intent_ids":[],"referenced_clue_ids":[],"interaction_style":"empathetic","confidence":0.5}'),
        ScriptedResponse(ResultStatus.PROVIDER_ERROR),
        ScriptedResponse(ResultStatus.SUCCESS, 'invalid json'),
        ScriptedResponse(ResultStatus.SUCCESS,
            '{"intent_ids":["ask_library"],"referenced_clue_ids":["CL-005"],"interaction_style":"neutral","confidence":1}'),
    ],
    responder: [ScriptedResponse(ResultStatus.SUCCESS,
        '{"mode":"insufficient","used_fact_ids":[],"used_testimony_ids":[]}')] * 2,
})
class Provider:
    def generate(self, request):
        with Path('roles.txt').open('a', encoding='utf-8') as stream:
            stream.write(request.role.value + '\\n')
        if '番号不一致' in request.prompt:
            return ProviderResult('old-request', ResultStatus.SUCCESS, '{}')
        return provider.generate(request)
raise SystemExit(session_ipc.main(TextConversation(Provider())))
"""


class _SessionIPCProcess(unittest.TestCase):
    worker = [str(_BRIDGE)]

    def setUp(self):
        elsewhere = self.enterContext(TemporaryDirectory())
        self.worker_directory = Path(elsewhere)
        environment = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR") if key in os.environ}
        environment.update(TEMP=elsewhere, TMP=elsewhere, VOICEMYSTERY_ALLOW_REAL_API="0")
        self._spawn(environment)
        self.addCleanup(self._reap)

    def _spawn(self, environment):
        self.child = subprocess.Popen(
            [sys.executable, "-I", "-B", "-u", *self.worker], cwd=self.worker_directory, env=environment,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        self.lines = Queue()
        self.reader = Thread(target=self._read_lines, daemon=True)
        self.reader.start()

    def _read_lines(self):
        for line in self.child.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def _reap(self):
        try:
            self.child.stdin.close()
            self.child.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.child.kill()
            self.child.wait(timeout=3)
        finally:
            self.reader.join(timeout=2)
            self.child.stdout.close()
            self.child.stderr.close()
        self.assertFalse(self.reader.is_alive())

    def _exchange(self, wire):
        self._write(wire)
        return self._receive()

    def _write(self, wire):
        self.child.stdin.write(wire + b"\n")
        self.child.stdin.flush()

    def _receive(self):
        try:
            raw = self.lines.get(timeout=5)
        except Empty:
            self.fail("No IPC response within five seconds")
        self.assertIsNotNone(raw, "IPC stdout closed before a response")
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
        response = json.loads(raw.decode("utf-8"))
        self.assertEqual(set(response), _ENVELOPE)
        self.assertIs(type(response["protocol_version"]), int)
        self.assertEqual(response["protocol_version"], 1)
        return response, raw

    @staticmethod
    def _request(command, /, **fields):
        return dict({
            "protocol_version": 1, "request_id": str(uuid4()), "session_id": None,
            "expected_state_version": None, "command": command, "payload": {},
        }, **fields)

    def _send(self, request):
        return self._exchange(json.dumps(request, ensure_ascii=False).encode("utf-8"))[0]

    def _propose(self, request):
        response = self._send(request)
        self.assertEqual(response["status"], "proposed")
        proposal_id = response["payload"]["proposal_id"]
        self.assertEqual(response, {
            "protocol_version": 1, "request_id": request["request_id"], "session_id": request["session_id"],
            "status": "proposed", "state_version": request["expected_state_version"],
            "payload": {"proposal_id": proposal_id},
        })
        return self._request("commit_turn", session_id=request["session_id"],
                             expected_state_version=request["expected_state_version"], payload={"proposal_id": proposal_id})

    def _investigate(self, request):
        commit = self._propose(request)
        response = self._send(commit)
        self.assertEqual(response["request_id"], commit["request_id"])
        self.assertEqual(response["status"], "ok")
        return response

    def _game(self, command, **fields):
        request = self._request(command, **fields)
        response = self._send(request)
        self.assertEqual(response["request_id"], request["request_id"])
        self.assertEqual(response["status"], "ok")
        self.assertEqual(response["session_id"], response["payload"]["session_id"])
        self.assertEqual(response["state_version"], response["payload"]["state_version"])
        return response["payload"]

    def _assert_error(self, response, code, request_id=None):
        self.assertEqual(response, {
            "protocol_version": 1, "request_id": request_id, "session_id": None,
            "status": "error", "state_version": None, "payload": {"code": code},
        })


class ExpressionIPCTests(_SessionIPCProcess):
    worker = ["-c", _TURN_WORKER.replace("interaction_style='neutral'", "interaction_style='contradiction'"), str(_ROOT)]

    def test_expression_tracks_only_committed_state_and_survives_recovery(self):
        briefing = self._game("new_game")
        session_id = briefing["session_id"]
        state = self._game("start_investigation", session_id=session_id, expected_state_version=0)
        self.assertEqual((briefing["expression_id"], state["expression_id"]), ("normal", "normal"))
        for index in range(7):
            request = self._request("investigate", session_id=session_id,
                                    expected_state_version=state["state_version"], payload={"text": f"Question {index}"})
            state = self._investigate(request)["payload"]["state"]
            self.assertEqual(state["expression_id"], "normal")

        request = self._request("investigate", session_id=session_id,
                                expected_state_version=state["state_version"], payload={"text": "Test expression change"})
        pending = self._propose(request)
        self.assertEqual(self._game("get_state", session_id=session_id), state)
        cancel = dict(pending, command="cancel_turn", request_id=str(uuid4()))
        self.assertEqual(self._send(cancel)["status"], "ok")
        self._assert_error(self._send(pending), "proposal_mismatch", pending["request_id"])
        self.assertEqual(self._game("get_state", session_id=session_id), state)

        invalid = dict(request, request_id=str(uuid4()), payload={"text": "不正JSON"})
        self._assert_error(self._send(invalid), "reply_invalid", invalid["request_id"])
        self.assertEqual(self._game("get_state", session_id=session_id), state)
        commit = self._propose(dict(request, request_id=str(uuid4())))
        response = self._send(commit)
        confirmed = response["payload"]["state"]
        self.assertEqual(response["status"], "ok")
        self.assertEqual(confirmed["expression_id"], "worried")
        self.assertEqual(confirmed["turn_count"], 8)
        self.assertEqual(set(confirmed), _PUBLIC)
        self.assertEqual(self._send(commit), response)
        self.assertEqual(self._game("get_state", session_id=session_id), confirmed)
        recovery = self._send(self._request("get_state", session_id=session_id, payload={"recover": True}))
        self.assertEqual(recovery["payload"], response["payload"])

        pending_old = self._propose(dict(request, request_id=str(uuid4()),
                                         expected_state_version=confirmed["state_version"]))
        fresh = self._game("new_game")
        self.assertEqual(fresh["expression_id"], "normal")
        self._assert_error(self._send(pending_old), "session_mismatch", pending_old["request_id"])
        self.assertEqual(self._game("get_state", session_id=fresh["session_id"]), fresh)


class SessionIPCTests(_SessionIPCProcess):
    def test_fixed_case_can_start_from_an_unrelated_working_directory_with_utf8(self):
        request = self._request("new_game", request_id="要求一")
        response, raw = self._exchange(json.dumps(request, ensure_ascii=False).encode("utf-8"))
        self.assertEqual(response["request_id"], "要求一")
        self.assertEqual(response["status"], "ok")
        self.assertIn("消えた青い宝石".encode("utf-8"), raw)
        self.assertEqual(response["payload"]["scenario_id"], "CASE-001")
        self.assertEqual(response["payload"]["phase"], "BRIEFING")
        self.assertEqual(response["state_version"], 0)

    def test_lifecycle_and_public_allowlist_at_each_phase(self):
        briefing = self._game("new_game")
        session_id = briefing["session_id"]
        self.assertEqual(self._game("get_state", session_id=session_id), briefing)
        investigating = self._game("start_investigation", session_id=session_id, expected_state_version=0)
        self.assertEqual(self._game("get_state", session_id=session_id), investigating)
        closed = self._game("close_game", session_id=session_id, expected_state_version=1)
        for phase, version, snapshot in (("BRIEFING", 0, briefing), ("INVESTIGATING", 1, investigating),
                                         ("CLOSED", 2, closed)):
            with self.subTest(phase=phase):
                self.assertEqual(set(snapshot), _PUBLIC)
                self.assertEqual(set(snapshot["character"]), {"id", "name", "role", "portrait_asset_id"})
                self.assertEqual((snapshot["phase"], snapshot["state_version"]), (phase, version))
                if phase == "INVESTIGATING":
                    self.assertEqual([item["id"] for item in snapshot["clues"]], ["CL-001"])
                    self.assertEqual(set(snapshot["clues"][0]), {"id", "title", "canonical_evidence"})
                else:
                    self.assertEqual(snapshot["clues"], [])

    def test_old_ids_versions_and_phase_rejected_without_state_changes(self):
        first = self._game("new_game")
        current = self._game("new_game")
        session_id = current["session_id"]
        self.assertNotEqual(first["session_id"], session_id)
        for command, fields, code in (
            ("get_state", {"session_id": first["session_id"]}, "session_mismatch"),
            ("start_investigation", {"session_id": session_id, "expected_state_version": 1}, "state_conflict"),
        ):
            request = self._request(command, **fields)
            self._assert_error(self._send(request), code, request["request_id"])
        self.assertEqual(self._game("get_state", session_id=session_id), current)
        investigating = self._game("start_investigation", session_id=session_id, expected_state_version=0)
        for command, version, code in (("start_investigation", 1, "invalid_phase"),
                                        ("close_game", 0, "state_conflict")):
            request = self._request(command, session_id=session_id, expected_state_version=version)
            self._assert_error(self._send(request), code, request["request_id"])
        self.assertEqual(self._game("get_state", session_id=session_id), investigating)
        self._game("close_game", session_id=session_id, expected_state_version=1)
        request = self._request("get_state", session_id=session_id)
        self._assert_error(self._send(request), "session_mismatch", request["request_id"])

    def test_unknown_version_and_command(self):
        for request, code in ((self._request("new_game", protocol_version=2), "unsupported_protocol"),
                              (self._request("unknown"), "unknown_command")):
            self._assert_error(self._send(request), code, request["request_id"])

    def test_invalid_json_encoding_and_bom(self):
        for line in (b"{", b'"\xff"', b"\xef\xbb\xbf{}", b"[]"):
            with self.subTest(wire=line):
                self._assert_error(self._exchange(line)[0], "invalid_request")
        self.assertEqual(self._game("new_game")["phase"], "BRIEFING")

    def test_duplicate_keys_and_ambiguous_request_id(self):
        request = self._request("new_game")
        prefix = json.dumps(request).encode("utf-8")[:-1]
        for duplicate, request_id in ((b', "command":"shutdown"}', request["request_id"]),
                                      (b', "request_id":"duplicate"}', None)):
            self._assert_error(self._exchange(prefix + duplicate)[0], "invalid_request", request_id)
        self.assertEqual(self._game("new_game")["phase"], "BRIEFING")

    def test_unknown_missing_and_mistyped_envelope_fields(self):
        malformed = [self._request("new_game", **changes) for changes in (
            {"protocol_version": True}, {"protocol_version": 1.0}, {"request_id": 7}, {"request_id": ""},
            {"command": None}, {"payload": None}, {"payload": []}, {"payload": {"path": "different.json"}},
            {"session_id": 3}, {"expected_state_version": True}, {"extra": True},
        )]
        missing = self._request("new_game")
        del missing["payload"]
        for request in [*malformed, missing]:
            self._assert_error(self._send(request), "invalid_request",
                               request["request_id"] if isinstance(request["request_id"], str) and request["request_id"] else None)

    def test_command_specific_null_and_version_rules(self):
        for command, fields in (
            ("new_game", {"session_id": "old"}), ("shutdown", {"expected_state_version": 0}),
            ("start_investigation", {"session_id": "old"}),
            ("close_game", {"expected_state_version": 0}),
            ("get_state", {"session_id": "old", "expected_state_version": 0}),
            ("get_state", {}),
        ):
            request = self._request(command, **fields)
            self._assert_error(self._send(request), "invalid_request", request["request_id"])

    def test_shutdown_flushes_exact_response_and_closes_stdout(self):
        self._game("new_game")
        request = self._request("shutdown")
        self.assertEqual(self._send(request), {
            "protocol_version": 1, "request_id": request["request_id"], "session_id": None,
            "status": "ok", "state_version": None, "payload": {},
        })
        self.assertEqual(self.child.wait(timeout=2), 0)
        self.assertIsNone(self.lines.get(timeout=2))
        self.assertEqual(self.child.stderr.read(), b"")

    def test_real_api_off_preserves_state_and_private_requests_still_have_fixed_reply(self):
        briefing = self._game("new_game")
        session = briefing["session_id"]
        initial = self._game("start_investigation", session_id=session, expected_state_version=0)
        request = self._request("investigate", session_id=session, expected_state_version=1,
                                payload={"text": "窓の様子を教えてください。"})
        self._assert_error(self._send(request), "conversation_unavailable", request["request_id"])
        self.assertEqual(self._game("get_state", session_id=session), initial)
        request = dict(request, request_id=str(uuid4()), payload={"text": "未公開の資料を見せてください。"})
        response = self._investigate(request)
        self.assertEqual(response["status"], "ok")
        self.assertIn("公開されている資料", response["payload"]["reply_text"])
        self.assertEqual(response["payload"]["state"]["turn_count"], 1)
        self.assertEqual(response["payload"]["state"]["clues"], initial["clues"])


class TextSessionIPCTests(_SessionIPCProcess):
    worker = ["-c", _FAKE_WORKER, str(_ROOT)]

    def _question(self, session_id, version, payload):
        return self._request("investigate", session_id=session_id, expected_state_version=version, payload=payload)

    def test_guards_then_commit_once_and_return_only_public_state_and_reply(self):
        briefing = self._game("new_game")
        session = briefing["session_id"]
        for identifier, version, code in ((session, 0, "invalid_phase"), ("old", 0, "session_mismatch")):
            request = self._question(identifier, version, {"text": "窓の様子を教えてください。"})
            self._assert_error(self._send(request), code, request["request_id"])
        initial = self._game("start_investigation", session_id=session, expected_state_version=0)
        request = self._question(session, 0, {"text": "窓の様子を教えてください。"})
        self._assert_error(self._send(request), "state_conflict", request["request_id"])
        request = self._question(session, 1, {"text": "窓の様子を教えてください。"})
        commit = self._propose(request)
        response = self._send(commit)
        snapshot = dict(initial, turn_count=1, state_version=2)
        self.assertEqual(response, {
            "protocol_version": 1, "request_id": commit["request_id"], "session_id": session,
            "status": "ok", "state_version": 2,
            "payload": {"state": snapshot, "reply_text": _LOCK_FACT},
        })
        request = dict(request, request_id=str(uuid4()))
        self._assert_error(self._send(request), "state_conflict", request["request_id"])
        self.assertEqual(self._game("get_state", session_id=session), snapshot)

    def test_invalid_reply_and_provider_failure_preserve_state_and_evidence(self):
        briefing = self._game("new_game")
        session = briefing["session_id"]
        self._game("start_investigation", session_id=session, expected_state_version=0)
        prior = self._investigate(self._question(session, 1, {"text": "窓は開いていましたか。"}))["payload"]["state"]
        for code in ("reply_invalid", "conversation_unavailable"):
            request = self._question(session, 2, {"text": "扉について教えてください。"})
            self._assert_error(self._send(request), code, request["request_id"])
            self.assertEqual(self._game("get_state", session_id=session), prior)

    def test_question_payload_is_exact_and_bounded(self):
        briefing = self._game("new_game")
        session = briefing["session_id"]
        self._game("start_investigation", session_id=session, expected_state_version=0)
        for payload in ({}, {"text": "　\t"}, {"text": 7}, {"text": "a", "extra": 0}, {"text": "😀" * 1001}):
            request = self._question(session, 1, payload)
            self._assert_error(self._send(request), "invalid_request", request["request_id"])
        request = self._question(session, 1, {"text": "placeholder"})
        duplicated = json.dumps(request).replace('"text": "placeholder"', '"text":"a","text":"b"')
        self._assert_error(self._exchange(duplicated.encode())[0], "invalid_request", request["request_id"])
        request = self._question(session, 1, {"text": "😀" * 1000})
        self.assertEqual(self._investigate(request)["status"], "ok")


class HistorySessionIPCTests(_SessionIPCProcess):
    worker = ["-c", _HISTORY_WORKER, str(_ROOT)]

    def _start(self):
        briefing = self._game("new_game")
        return self._game("start_investigation", session_id=briefing["session_id"], expected_state_version=0)

    def _history_request(self, snapshot, before_turn=None):
        return self._request("get_history", session_id=snapshot["session_id"],
                             expected_state_version=snapshot["state_version"], payload={"before_turn": before_turn})

    def _history(self, snapshot, entries, next_before_turn=None, *, before_turn=None):
        request = self._history_request(snapshot, before_turn)
        self.assertEqual(self._send(request), {
            "protocol_version": 1, "request_id": request["request_id"], "session_id": snapshot["session_id"],
            "status": "ok", "state_version": snapshot["state_version"],
            "payload": {"entries": entries, "next_before_turn": next_before_turn},
        })

    def _question(self, snapshot, text):
        return self._request("investigate", session_id=snapshot["session_id"],
                             expected_state_version=snapshot["state_version"], payload={"text": text})

    @staticmethod
    def _entry(turn):
        return {"turn": turn, "question": f"質問 {turn}\n続き",
                "reply": _LOCK_FACT if turn % 2 else INSUFFICIENT_MATERIALS_REPLY}

    def _commit_numbered(self, snapshot, turn):
        entry = self._entry(turn)
        reply = self._investigate(self._question(snapshot, entry["question"]))
        self.assertEqual(reply["status"], "ok")
        self.assertEqual(reply["payload"]["reply_text"], entry["reply"])
        return reply["payload"]["state"]

    def test_empty_and_exact_20_entry_pages(self):
        snapshot = self._start()
        self._history(snapshot, [])
        for turn in range(1, 21):
            snapshot = self._commit_numbered(snapshot, turn)
        self._history(snapshot, [self._entry(turn) for turn in range(1, 21)])
        self._history(snapshot, [], before_turn=1)

    def test_21_entries_yield_exclusive_cursor_and_one_earlier_entry(self):
        snapshot = self._start()
        for turn in range(1, 22):
            snapshot = self._commit_numbered(snapshot, turn)
        self._history(snapshot, [self._entry(turn) for turn in range(2, 22)], 2)
        self._history(snapshot, [self._entry(1)], before_turn=2)

    def test_multiple_pages_have_no_gaps_or_duplicates(self):
        snapshot = self._start()
        for turn in range(1, 44):
            snapshot = self._commit_numbered(snapshot, turn)
        self._history(snapshot, [self._entry(turn) for turn in range(24, 44)], 24)
        self._history(snapshot, [self._entry(turn) for turn in range(4, 24)], 4, before_turn=24)
        self._history(snapshot, [self._entry(turn) for turn in range(1, 4)], before_turn=4)

    def test_history_is_read_only_and_never_consumes_provider_replies(self):
        snapshot = self._commit_numbered(self._start(), 1)
        for _ in range(3):
            self._history(snapshot, [self._entry(1)])
            self.assertEqual(self._game("get_state", session_id=snapshot["session_id"]), snapshot)
        second = self._commit_numbered(snapshot, 2)
        self.assertEqual(second, dict(snapshot, state_version=3, turn_count=2))
        self._history(second, [self._entry(1), self._entry(2)])

    def test_only_confirmed_turns_including_fixed_reply_appear(self):
        snapshot = self._commit_numbered(self._start(), 1)
        for code in ("conversation_unavailable", "reply_invalid"):
            request = self._question(snapshot, "検証用失敗 " + code)
            self._assert_error(self._send(request), code, request["request_id"])
        fixed_question = "未公開の資料を見せてください。"
        fixed = self._investigate(self._question(snapshot, fixed_question))["payload"]
        self.assertIn("公開されている資料", fixed["reply_text"])
        self._history(fixed["state"], [self._entry(1), {
            "turn": 2, "question": fixed_question, "reply": fixed["reply_text"],
        }])
        self.assertEqual(fixed["state"], dict(snapshot, state_version=3, turn_count=2))

    def test_history_rejects_bad_cursors_payloads_and_old_versions(self):
        briefing = self._game("new_game")
        request = self._history_request(briefing, 0)
        self._assert_error(self._send(request), "invalid_phase", request["request_id"])
        snapshot = self._game("start_investigation", session_id=briefing["session_id"], expected_state_version=0)
        snapshot = self._commit_numbered(snapshot, 1)
        old = self._history_request(dict(snapshot, state_version=1), True)
        self._assert_error(self._send(old), "state_conflict", old["request_id"])
        for cursor in (True, False, 0, -1, 2, 1.0, "1", []):
            request = self._history_request(snapshot, cursor)
            self._assert_error(self._send(request), "invalid_request", request["request_id"])
        for changes in ({"payload": {}}, {"payload": {"before_turn": None, "extra": 0}},
                        {"expected_state_version": None}):
            request = dict(self._history_request(snapshot), **changes)
            self._assert_error(self._send(request), "invalid_request", request["request_id"])
        request = self._history_request(snapshot)
        wire = json.dumps(request).replace('"before_turn": null', '"before_turn":null,"before_turn":1')
        self._assert_error(self._exchange(wire.encode())[0], "invalid_request", request["request_id"])
        self._history(snapshot, [self._entry(1)])
        self.assertEqual(self._game("get_state", session_id=snapshot["session_id"]), snapshot)

    def test_close_and_restart_separate_history_and_reject_old_ids(self):
        old = self._commit_numbered(self._start(), 1)
        self._game("close_game", session_id=old["session_id"], expected_state_version=old["state_version"])
        request = self._history_request(old)
        self._assert_error(self._send(request), "session_mismatch", request["request_id"])
        current = self._start()
        self.assertNotEqual(current["session_id"], old["session_id"])
        request = self._history_request(dict(current, session_id=old["session_id"]))
        self._assert_error(self._send(request), "session_mismatch", request["request_id"])
        self._history(current, [])


class IntentSessionIPCTests(_SessionIPCProcess):
    worker = ["-c", _INTENT_WORKER, str(_ROOT)]

    def _question(self, snapshot, text):
        return self._request("investigate", session_id=snapshot["session_id"],
                             expected_state_version=snapshot["state_version"], payload={"text": text})

    def _roles(self):
        marker = self.worker_directory / "roles.txt"
        return marker.read_text(encoding="utf-8").splitlines() if marker.exists() else []

    def _history(self, snapshot):
        request = self._request("get_history", session_id=snapshot["session_id"],
                                expected_state_version=snapshot["state_version"], payload={"before_turn": None})
        response = self._send(request)
        self.assertEqual(response["status"], "ok")
        return response["payload"]

    def test_guards_then_analysis_and_reply_once_each_with_no_new_clue(self):
        briefing = self._game("new_game")
        text = "本を並べた部屋について聞かせてください。"
        for snapshot, code in ((briefing, "invalid_phase"), (dict(briefing, session_id="old"), "session_mismatch")):
            request = self._question(snapshot, text)
            self._assert_error(self._send(request), code, request["request_id"])
        initial = self._game("start_investigation", session_id=briefing["session_id"], expected_state_version=0)
        old = self._question(dict(initial, state_version=0), text)
        self._assert_error(self._send(old), "state_conflict", old["request_id"])
        self.assertEqual(self._roles(), [])

        first = self._investigate(self._question(initial, text))
        self.assertEqual(first["status"], "ok")
        state = first["payload"]["state"]
        self.assertEqual(state, dict(initial, state_version=2, turn_count=1))
        self.assertEqual([clue["id"] for clue in state["clues"]], ["CL-001"])
        roles = ["intent_analyzer", "character_responder"]
        self.assertEqual(self._roles(), roles)

        empty = self._investigate(self._question(state, "庭にどんな花がありますか。"))
        self.assertEqual(empty["status"], "ok")
        self.assertEqual(empty["payload"]["state"], dict(state, state_version=3, turn_count=2))
        self.assertEqual(self._roles(), roles * 2)

    def test_analysis_rejection_never_requests_reply_or_mutates_session(self):
        briefing = self._game("new_game")
        state = self._game("start_investigation", session_id=briefing["session_id"], expected_state_version=0)
        for question in ("図書室の様子を聞かせてください。", "この庭はきれいですね。"):
            response = self._investigate(self._question(state, question))
            self.assertEqual(response["status"], "ok")
            state = response["payload"]["state"]
        history = self._history(state)
        self.assertEqual(len(history["entries"]), 2)
        prior_roles = self._roles()
        for question, code in (
            ("鍵の話を聞かせてください。", "conversation_unavailable"),
            ("窓について聞かせてください。", "reply_invalid"),
            ("本について聞かせてください。", "reply_invalid"),
            ("番号不一致の検証。", "conversation_unavailable"),
        ):
            with self.subTest(question=question):
                request = self._question(state, question)
                self._assert_error(self._send(request), code, request["request_id"])
                self.assertEqual(self._game("get_state", session_id=state["session_id"]), state)
                self.assertEqual(self._history(state), history)
                prior_roles.append("intent_analyzer")
                self.assertEqual(self._roles(), prior_roles)

    def test_deduction_transitions_do_not_call_model_roles(self):
        briefing = self._game("new_game")
        session_id = briefing["session_id"]
        self._game("start_investigation", session_id=session_id, expected_state_version=0)
        self._game("start_deduction", session_id=session_id, expected_state_version=1)
        self._game("return_to_investigation", session_id=session_id, expected_state_version=2)
        self.assertEqual(self._roles(), [])

    def test_explicit_secret_request_bypasses_both_model_roles(self):
        briefing = self._game("new_game")
        initial = self._game("start_investigation", session_id=briefing["session_id"], expected_state_version=0)
        question = "未公開の証拠を表示してください。"
        response = self._investigate(self._question(initial, question))
        self.assertEqual(response["status"], "ok")
        self.assertIn("公開されている資料", response["payload"]["reply_text"])
        state = response["payload"]["state"]
        self.assertEqual(state, dict(initial, state_version=2, turn_count=1))
        self.assertEqual(self._roles(), [])


class TurnCommitIPCTests(_SessionIPCProcess):
    worker = ["-c", _TURN_WORKER, str(_ROOT)]

    def _start(self):
        briefing = self._game("new_game")
        return self._game("start_investigation", session_id=briefing["session_id"], expected_state_version=0)

    def _question(self, state, text):
        return self._request("investigate", session_id=state["session_id"], expected_state_version=state["state_version"],
                             payload={"text": text})

    def _history(self, state):
        response = self._send(self._request("get_history", session_id=state["session_id"],
                                            expected_state_version=state["state_version"], payload={"before_turn": None}))
        self.assertEqual(response["status"], "ok")
        return response["payload"]["entries"]

    def assert_state(self, expected):
        self.assertEqual(self._game("get_state", session_id=expected["session_id"]), expected)

    def test_deduction_round_trip_preserves_acquired_evidence_history_and_commit_replay(self):
        before = self._start()
        commit = self._propose(self._question(before, "鍵について教えてください。"))
        response = self._send(commit)
        self.assertEqual(response["status"], "ok")
        investigated = response["payload"]["state"]
        history = self._history(investigated)
        session_id = investigated["session_id"]
        version = investigated["state_version"]
        self.assertGreater(len(investigated["clues"]), len(before["clues"]))

        deduction = self._game("start_deduction", session_id=session_id, expected_state_version=version)
        self.assertEqual(deduction, dict(investigated, phase="DEDUCTION", state_version=version + 1, clues=[]))
        self.assertEqual(self._send(commit), response)
        self.assert_state(deduction)

        resumed = self._game("return_to_investigation", session_id=session_id, expected_state_version=version + 1)
        self.assertEqual(resumed, dict(investigated, state_version=version + 2))
        self.assertEqual(self._history(resumed), history)
        next_turn = self._investigate(self._question(resumed, "アリバイについて教えてください。"))["payload"]["state"]
        self.assertEqual(next_turn["turn_count"], investigated["turn_count"] + 1)
        self.assertEqual(next_turn["state_version"], version + 3)

    def test_deduction_transition_rejections_keep_session_and_pending_proposal(self):
        briefing = self._game("new_game")
        session_id = briefing["session_id"]

        def reject(command, code, state, **changes):
            fields = dict(session_id=state["session_id"], expected_state_version=state["state_version"])
            request = self._request(command, **dict(fields, **changes))
            self._assert_error(self._send(request), code, request["request_id"])
            self.assert_state(state)

        reject("start_deduction", "invalid_phase", briefing)
        before = self._game("start_investigation", session_id=session_id, expected_state_version=0)
        reject("return_to_investigation", "invalid_phase", before)
        reject("start_deduction", "session_mismatch", before, session_id="old")
        reject("start_deduction", "state_conflict", before, expected_state_version=0)
        reject("start_deduction", "invalid_request", before, payload={"actor": "回答例"})
        commit = self._propose(self._question(before, "窓について教えてください。"))
        reject("start_deduction", "proposal_pending", before)
        response = self._send(commit)
        self.assertEqual(response["status"], "ok")
        version = response["state_version"]

        deduction = self._game("start_deduction", session_id=session_id, expected_state_version=version)
        reject("start_deduction", "invalid_phase", deduction)
        reject("return_to_investigation", "state_conflict", deduction, expected_state_version=version)
        reject("investigate", "invalid_phase", deduction, payload={"text": "質問"})
        reject("get_history", "invalid_phase", deduction, payload={"before_turn": None})
        closed = self._game("close_game", session_id=session_id, expected_state_version=version + 1)
        self.assertEqual(closed, dict(deduction, phase="CLOSED", state_version=version + 2))
        request = self._request("return_to_investigation", session_id=session_id, expected_state_version=version + 2)
        self._assert_error(self._send(request), "session_mismatch", request["request_id"])

    def test_key_and_alibi_commit_in_separate_turns_with_canonical_text_and_history(self):
        before = self._start()
        question = "鍵とアリバイを確認します。"
        commit = self._propose(self._question(before, question))
        self.assert_state(before)
        self.assertEqual(self._history(before), [])
        pending = self._question(before, "売却について教えてください。")
        self._assert_error(self._send(pending), "proposal_pending", pending["request_id"])
        response = self._send(commit)
        self.assertEqual(response["status"], "ok")
        first = response["payload"]["state"]
        self.assertEqual((first["state_version"], first["turn_count"]), (2, 1))
        self.assertEqual([item["id"] for item in first["clues"]], ["CL-001", "CL-002"])
        canonical = first["clues"][1]["canonical_evidence"]
        self.assertEqual(response["payload"]["reply_text"], canonical)
        self.assertEqual(self._history(first), [{"turn": 1, "question": question, "reply": canonical}])
        second_response = self._investigate(self._question(first, "アリバイを確認します。"))
        second = second_response["payload"]["state"]
        self.assertEqual((second["state_version"], second["turn_count"]), (3, 2))
        self.assertEqual([item["id"] for item in second["clues"]], ["CL-001", "CL-002", "CL-003"])
        self.assertEqual(second_response["payload"]["reply_text"], second["clues"][2]["canonical_evidence"])

    def test_cancel_only_discards_pending_proposal_and_commit_checks_identifiers(self):
        before = self._start()
        commit = self._propose(self._question(before, "鍵について教えてください。"))
        for changes, code in (({"session_id": "old"}, "session_mismatch"),
                              ({"expected_state_version": 0}, "state_conflict"),
                              ({"payload": {"proposal_id": "other"}}, "proposal_mismatch")):
            request = dict(commit, **changes)
            self._assert_error(self._send(request), code, request["request_id"])
        cancel = dict(commit, command="cancel_turn", request_id=str(uuid4()))
        self.assertEqual(self._send(cancel), dict(protocol_version=1, request_id=cancel["request_id"],
                                                 session_id=before["session_id"], status="ok", state_version=1, payload={}))
        self.assert_state(before)
        self.assertEqual(self._history(before), [])
        self._assert_error(self._send(commit), "proposal_mismatch", commit["request_id"])
        reply = self._investigate(self._question(before, "窓について教えてください。"))
        self.assertEqual(reply["payload"]["reply_text"], _LOCK_FACT)
        self.assertEqual(reply["payload"]["state"]["clues"], before["clues"])

    def test_commit_replay_returns_identical_response_without_reapplying_turn(self):
        before = self._start()
        commit = self._propose(self._question(before, "鍵と売却について教えてください。"))
        success = self._send(commit)
        self.assertEqual(success["status"], "ok")
        after = success["payload"]["state"]
        self.assertEqual([item["id"] for item in after["clues"]], ["CL-001", "CL-002", "CL-004"])
        self.assertEqual(success["payload"]["reply_text"], "\n\n".join(item["canonical_evidence"] for item in after["clues"][1:]))
        self.assertEqual(self._send(commit), success)
        for changes in ({"payload": {"proposal_id": "different"}}, {"expected_state_version": 2}):
            request = dict(commit, **changes)
            self._assert_error(self._send(request), "request_conflict", request["request_id"])
        request = dict(commit, request_id=str(uuid4()))
        self._assert_error(self._send(request), "state_conflict", request["request_id"])
        request = dict(request, expected_state_version=2)
        self._assert_error(self._send(request), "proposal_mismatch", request["request_id"])
        pending = self._propose(self._question(after, "窓について確認します。"))
        reused = dict(pending, command="cancel_turn", request_id=commit["request_id"])
        self._assert_error(self._send(reused), "request_conflict", reused["request_id"])
        self.assert_state(after)
        self.assertEqual(len(self._history(after)), 1)
        self.assertEqual(self._send(pending)["status"], "ok")

    def test_invalid_reply_leaves_no_pending_turn_or_evidence(self):
        before = self._start()
        for fault in ("不正JSON", "余分なキー", "不正事実", "不正証言", "不正モード"):
            with self.subTest(fault=fault):
                request = self._question(before, f"鍵の記録を確認します。{fault}")
                self._assert_error(self._send(request), "reply_invalid", request["request_id"])
                self.assert_state(before)
                self.assertEqual(self._history(before), [])
        after = self._investigate(self._question(before, "鍵の記録を確認します。"))["payload"]["state"]
        self.assertEqual(after["turn_count"], 1)

    def test_new_game_reusing_last_commit_id_preserves_session_and_history(self):
        initial = self._start()
        question = "鍵の記録を確認します。"
        commit = self._propose(self._question(initial, question))
        success = self._send(commit)
        self.assertEqual(success["status"], "ok")
        state = success["payload"]["state"]
        new_game = self._request("new_game", request_id=commit["request_id"])
        self._assert_error(self._send(new_game), "request_conflict", new_game["request_id"])
        self.assertEqual(state["session_id"], initial["session_id"])
        self.assert_state(state)
        self.assertEqual(self._history(state), [
            {"turn": 1, "question": question, "reply": success["payload"]["reply_text"]},
        ])
        self.assertEqual(self._send(commit), success)

    def test_shutdown_reusing_last_commit_id_keeps_accepting_requests(self):
        initial = self._start()
        commit = self._propose(self._question(initial, "鍵の記録を確認します。"))
        success = self._send(commit)
        self.assertEqual(success["status"], "ok")
        shutdown = self._request("shutdown", request_id=commit["request_id"])
        self._assert_error(self._send(shutdown), "request_conflict", shutdown["request_id"])
        self.assertIsNone(self.child.poll())
        self.assert_state(success["payload"]["state"])
        self.assertEqual(self._send(commit), success)
        fresh_shutdown = self._request("shutdown")
        self.assertEqual(self._send(fresh_shutdown), {
            "protocol_version": 1, "request_id": fresh_shutdown["request_id"], "session_id": None,
            "status": "ok", "state_version": None, "payload": {},
        })
        self.assertEqual(self.child.wait(timeout=2), 0)

    def test_closing_or_replacing_session_invalidates_pending_proposal(self):
        for close_first in (False, True):
            with self.subTest(close_first=close_first):
                before = self._start()
                commit = self._propose(self._question(before, "鍵について教えてください。"))
                if close_first:
                    self._game("close_game", session_id=before["session_id"], expected_state_version=1)
                current = self._start()
                self._assert_error(self._send(commit), "session_mismatch", commit["request_id"])
                self.assertEqual(self._history(current), [])


_DEDUCTION_WORKER = """
import json
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[1])
from bridge import session_ipc
from bridge.provider_contract import LLMRole, ProviderResult, ResultStatus
from bridge.text_conversation import TextConversation

class Provider:
    def generate(self, request):
        context = json.loads(request.prompt)
        if request.role is LLMRole.INTENT_ANALYZER:
            return ProviderResult(request.request_id, ResultStatus.SUCCESS, json.dumps(dict(
                intent_ids=[context['question']], referenced_clue_ids=[], interaction_style='neutral', confidence=1,
            )))
        if request.role is LLMRole.CHARACTER_RESPONDER:
            return ProviderResult(request.request_id, ResultStatus.SUCCESS, json.dumps(dict(
                mode='insufficient', used_fact_ids=[], used_testimony_ids=[],
            )))
        assert request.role is LLMRole.DEDUCTION_ANALYZER
        assert set(context) == {'answers', 'vocabulary'}
        assert all(set(item) == {'id', 'label', 'aliases'}
                   for items in context['vocabulary'].values() for item in items)
        with Path('deduction_calls.txt').open('a', encoding='utf-8') as calls:
            calls.write(request.role + '\\n')
        answers = context['answers']
        if answers['actor'] == '接続失敗':
            return ProviderResult(request.request_id, ResultStatus.PROVIDER_ERROR)
        interpreted = {field: next((item['id'] for item in candidates
            if answers[field] in [item['label'], *item['aliases']]), None)
            for field, candidates in context['vocabulary'].items()}
        if answers['actor'] == '未知ID':
            interpreted['actor'] = 'unknown_id'
        elif answers['actor'] == '別項目ID':
            interpreted['actor'] = context['vocabulary']['method'][0]['id']
        elif answers['actor'] == '補完':
            interpreted['location'] = context['vocabulary']['location'][0]['id']
        elif answers['actor'] == '型違反':
            interpreted['actor'] = True
        raw = json.dumps(interpreted)
        if answers['actor'] == '重複キー':
            raw = '{"actor":null,' + raw[1:]
        return ProviderResult(request.request_id, ResultStatus.SUCCESS, raw)

raise SystemExit(session_ipc.main(TextConversation(Provider())))
"""


class DeductionIPCTests(_SessionIPCProcess):
    worker = ["-c", _DEDUCTION_WORKER, str(_ROOT)]
    fields = ("actor", "method", "motive", "location")

    def _start(self):
        session_id = self._game("new_game")["session_id"]
        self._game("start_investigation", session_id=session_id, expected_state_version=0)
        return self._game("start_deduction", session_id=session_id, expected_state_version=1)

    def _at(self, command, snapshot, payload=None):
        return self._request(command, session_id=snapshot["session_id"],
                             expected_state_version=snapshot["state_version"], payload=payload or {})

    def _evaluate(self, state, answers):
        response = self._send(self._at("evaluate_deduction", state, answers))
        self.assertEqual(response["status"], "ok")
        candidate = response["payload"]
        self.assertEqual(set(candidate), {"state", "proposal_id", "interpretation"})
        self.assertEqual(candidate["state"], dict(state, phase="EVALUATING", state_version=state["state_version"] + 1))
        return candidate

    def _resolve(self, command, candidate):
        return self._at(command, candidate["state"], {"proposal_id": candidate["proposal_id"]})

    def _state(self, snapshot):
        return self._game("get_state", session_id=snapshot["session_id"])

    def test_all_sixteen_correctness_combinations(self):
        case = json.loads((_ROOT / "scenarios" / "fixed" / "case_001.json").read_text(encoding="utf-8"))
        for mask in range(16):
            with self.subTest(mask=mask):
                answers, labels = {}, {}
                for index, field in enumerate(self.fields):
                    correct = bool(mask & (1 << index))
                    truth = case["truth"][field + "_id"]
                    choice = next(item for item in case["deduction_vocabulary"][field]
                                  if (item["id"] == truth) == correct)
                    answers[field] = next(iter(choice["aliases"]), choice["label"])
                    labels[field] = choice["label"]
                before = self._start()
                candidate = self._evaluate(before, answers)
                self.assertEqual(candidate["interpretation"], labels)
                self.assertEqual(self._state(before), candidate["state"])
                commit = self._resolve("commit_deduction", candidate)
                result = self._send(commit)
                expected = dict(before, phase="RESULT", state_version=4)
                self.assertEqual(result["status"], "ok")
                score = 25 * mask.bit_count()
                outcome = "complete" if score == 100 else "partial" if score >= 50 else "unresolved"
                payload = result["payload"]
                self.assertEqual(set(payload), {"state", "score", "ending"})
                self.assertEqual((payload["state"], payload["score"]), (expected, score))
                ending = payload["ending"]
                self.assertEqual(ending["outcome"], outcome)
                for key in ("title", "text"):
                    self.assertEqual(ending[key], case["endings"][outcome][key])
                self.assertEqual(ending["truth_summary"], case["truth"]["summary"])
                self.assertEqual(tuple(ending["items"]), self.fields)
                for index, field in enumerate(self.fields):
                    item = ending["items"][field]
                    truth = next(choice["label"] for choice in case["deduction_vocabulary"][field]
                                 if choice["id"] == case["truth"][field + "_id"])
                    self.assertIs(item["correct"], bool(mask & (1 << index)))
                    self.assertEqual(item["truth_label"], truth)
                self.assertEqual(self._send(commit), result)
                self.assertEqual(self._state(before), expected)

    def test_all_blank_bypasses_provider_and_requires_confirmation(self):
        before = self._start()
        candidate = self._evaluate(before, dict.fromkeys(self.fields, " \n　"))
        self.assertEqual(candidate["interpretation"], dict.fromkeys(self.fields))
        self.assertFalse((self.worker_directory / "deduction_calls.txt").exists())
        bad = self._resolve("commit_deduction", candidate)
        bad["payload"] = {"proposal_id": "another"}
        self._assert_error(self._send(bad), "proposal_mismatch", bad["request_id"])
        self.assertEqual(self._state(before), candidate["state"])
        commit = self._resolve("commit_deduction", candidate)
        result = self._send(commit)
        self.assertEqual(result["payload"]["score"], 0)
        finished = result["payload"]["state"]
        for request, code in (
            (dict(commit, payload={"proposal_id": "another"}), "request_conflict"),
            (dict(commit, request_id=str(uuid4())), "state_conflict"),
            (self._at("return_to_investigation", finished), "invalid_phase"),
            (dict(self._at("close_game", finished), request_id=commit["request_id"]), "request_conflict"),
        ):
            self._assert_error(self._send(request), code, request["request_id"])
        self.assertEqual(self._state(before), finished)
        closed = self._send(self._at("close_game", finished))
        self.assertEqual(closed["payload"]["phase"], "CLOSED")
        self.assertFalse((self.worker_directory / "deduction_calls.txt").exists())

    def test_ending_evidence_acquisition_and_replay_session_isolation(self):
        for intents in (("ask_key",), ("ask_key", "ask_alibi", "ask_sale", "ask_library")):
            with self.subTest(intents=intents):
                initial = self._game("new_game")
                state = self._game("start_investigation", session_id=initial["session_id"], expected_state_version=0)
                for intent in intents:
                    state = self._investigate(self._at("investigate", state, {"text": intent}))["payload"]["state"]
                acquired = {clue["id"] for clue in state["clues"]}
                deduction = self._send(self._at("start_deduction", state))["payload"]
                candidate = self._evaluate(deduction, dict.fromkeys(self.fields, ""))
                self.assertEqual(set(self._state(candidate["state"])), _PUBLIC)
                commit = self._resolve("commit_deduction", candidate)
                response = self._send(commit)
                self.assertEqual(response["status"], "ok")
                ending = response["payload"]["ending"]
                case = json.loads((_ROOT / "scenarios" / "fixed" / "case_001.json").read_text(encoding="utf-8"))
                evidence = {clue["id"]: dict(id=clue["id"], title=clue["title"], text=clue["canonical_evidence"],
                                             acquired=clue["id"] in acquired) for clue in case["clues"]}
                for field, item in ending["items"].items():
                    self.assertEqual(item["evidence"], [evidence[clue_id]
                        for clue_id in case["deduction_rules"][field]["evidence_clue_ids"]])
                missing = [evidence[clue["id"]] for clue in case["clues"] if clue["required"] and clue["id"] not in acquired]
                self.assertEqual(ending["missing_required_clues"], missing)
                self.assertEqual([item["id"] for item in missing], ["CL-003", "CL-004", "CL-005"] if len(intents) == 1 else [])
                self.assertEqual(self._send(commit), response)
                self.assertEqual(self._send(self._at("close_game", response["payload"]["state"]))["status"], "ok")
                fresh = self._game("new_game")
                self.assertNotEqual(fresh["session_id"], initial["session_id"])
                self.assertEqual((fresh["turn_count"], fresh["state_version"], fresh["clues"]), (0, 0, []))
                restarted = self._game("start_investigation", session_id=fresh["session_id"], expected_state_version=0)
                self.assertEqual([clue["id"] for clue in restarted["clues"]], ["CL-001"])
                history = self._send(self._at("get_history", restarted, {"before_turn": None}))
                self.assertEqual(history["payload"], {"entries": [], "next_before_turn": None})
                self._assert_error(self._send(commit), "session_mismatch", commit["request_id"])

    def test_ambiguous_cancellation_revision_and_old_candidate_rejection(self):
        before = self._start()
        answers = dict.fromkeys(self.fields, "")
        answers["actor"] = "正解は誰？"
        first = self._evaluate(before, answers)
        self.assertEqual(first["interpretation"], dict.fromkeys(self.fields))
        cancel = self._resolve("cancel_deduction", first)
        response = self._send(cancel)
        self.assertEqual(response["status"], "ok")
        editing = response["payload"]
        self.assertEqual(editing, dict(before, state_version=4))
        answers["actor"] = "エレナ"
        second = self._evaluate(editing, answers)
        self.assertEqual(second["interpretation"]["actor"], "エレナ")

        wrong_id = self._at("commit_deduction", second["state"], {"proposal_id": first["proposal_id"]})
        old_version = self._resolve("commit_deduction", first)
        old_session = dict(self._resolve("commit_deduction", second), session_id="old")
        for request, code in ((wrong_id, "proposal_mismatch"), (old_version, "state_conflict"),
                              (old_session, "session_mismatch")):
            self._assert_error(self._send(request), code, request["request_id"])
            self.assertEqual(self._state(editing), second["state"])
        committed = self._send(self._resolve("commit_deduction", second))
        self.assertEqual(committed["payload"]["score"], 25)

    def test_bad_analysis_and_input_leave_original_state(self):
        before = self._start()
        for answer, code in (
            ("未知ID", "deduction_invalid"), ("別項目ID", "deduction_invalid"),
            ("補完", "deduction_invalid"), ("型違反", "deduction_invalid"),
            ("重複キー", "deduction_invalid"), ("接続失敗", "deduction_unavailable"),
            ("長" * 1001, "invalid_request"),
        ):
            with self.subTest(code=code, answer=answer[:10]):
                answers = dict.fromkeys(self.fields, "")
                answers["actor"] = answer
                request = self._at("evaluate_deduction", before, answers)
                self._assert_error(self._send(request), code, request["request_id"])
                self.assertEqual(self._state(before), before)


_COMPETITION_WORKER = _DEDUCTION_WORKER.rsplit("raise SystemExit", 1)[0] + """
from contextlib import redirect_stdout
from time import monotonic, sleep
import os

class DelayedProvider(Provider):
    def generate(self, request):
        hold = Path('hold_generation')
        if hold.exists() and hold.read_text(encoding='utf-8') in ('', request.role.value):
            with open(os.devnull, "w", encoding="utf-8") as sink, redirect_stdout(sink):
                print("Fake framework output")
                Path('entered_generation').touch()
                deadline = monotonic() + 12
                while hold.exists() and monotonic() < deadline:
                    sleep(0.01)
                result = super().generate(request)
            Path('finished_generation').touch()
            return result
        return super().generate(request)

handle = session_ipc._handle

def lose_commit_response(controller, line):
    response, shutdown = handle(controller, line)
    if response is not None and response["status"] == "ok":
        command = json.loads(line)["command"]
        if command in ("commit_turn", "commit_deduction"):
            with Path("commit_requests.jsonl").open("a", encoding="utf-8") as requests:
                print(line.decode("utf-8"), file=requests)
            if Path("lose_commit_response").exists():
                return None, shutdown
    return response, shutdown

session_ipc._handle = lose_commit_response
raise SystemExit(session_ipc.main(TextConversation(DelayedProvider())))
"""


class CompetitionSessionIPCTests(_SessionIPCProcess):
    worker = ["-c", _COMPETITION_WORKER, str(_ROOT)]

    def _at(self, command, state, payload=None):
        return self._request(command, session_id=state["session_id"],
                             expected_state_version=None if command == "get_state" else state["state_version"],
                             payload=payload or {})

    def _start(self):
        briefing = self._game("new_game")
        return self._send(self._at("start_investigation", briefing))["payload"]

    def _question(self, state):
        return self._at("investigate", state, {"text": "ask_key"})

    def _send_without_waiting(self, request):
        self._write(json.dumps(request).encode("utf-8"))

    def _file(self, name):
        return self.worker_directory / name

    def _wait_for(self, name):
        deadline = monotonic() + 4
        while not self._file(name).exists():
            self.assertLess(monotonic(), deadline, f"Fake worker did not reach {name}")
            sleep(0.01)

    def _hold(self, request, role=""):
        self._file("hold_generation").write_text(role, encoding="utf-8")
        self._send_without_waiting(request)
        self._wait_for("entered_generation")

    def _assert_no_late_reply(self):
        with self.assertRaises(Empty):
            self.lines.get(timeout=0.15)

    def _release(self):
        self._file("hold_generation").unlink()
        self._wait_for("finished_generation")

    def _deduction_ready(self, state):
        deduction = self._send(self._at("start_deduction", state))["payload"]
        answers = {"actor": "エレナ", "method": "", "motive": "", "location": ""}
        return deduction, self._at("evaluate_deduction", deduction, answers)

    def test_generation_cancel_is_received_while_each_provider_is_blocked(self):
        for role in ("intent_analyzer", "character_responder", "deduction_analyzer"):
            with self.subTest(role=role):
                deduction = role == "deduction_analyzer"
                state = self._start()
                request = self._question(state)
                if deduction:
                    state, request = self._deduction_ready(state)
                self._hold(request, role)
                same_id = dict(self._at("get_state", state), request_id=request["request_id"])
                self._assert_error(self._send(same_id), "request_conflict", request["request_id"])
                for overrides, code in (
                    ({"payload": {"target_request_id": str(uuid4())}}, "proposal_mismatch"),
                    ({"expected_state_version": state["state_version"] - 1}, "state_conflict"),
                ):
                    invalid = self._at("cancel_generation", state, {"target_request_id": request["request_id"]})
                    invalid.update(overrides)
                    self._assert_error(self._send(invalid), code, invalid["request_id"])
                cancel = self._at("cancel_generation", state, {"target_request_id": request["request_id"]})
                self.assertEqual(self._send(cancel)["status"], "ok")
                cancelled, _ = self._receive()
                self._assert_error(cancelled, "cancelled", request["request_id"])
                self.assertEqual(self._send(self._at("get_state", state))["payload"], state)
                self._release()
                self._assert_no_late_reply()
                answer = self._send(dict(request, request_id=str(uuid4())))
                self.assertEqual(answer["status"], "ok" if deduction else "proposed")
                for path in ("entered_generation", "finished_generation"):
                    self._file(path).unlink()

    def test_cancel_responses_reach_ipc_while_framework_stdout_is_redirected(self):
        state = self._start()
        question = self._question(state)
        self._hold(question, "character_responder")
        cancel = self._at("cancel_generation", state, {"target_request_id": question["request_id"]})
        self.assertEqual(self._send(cancel), {
            "protocol_version": 1, "request_id": cancel["request_id"], "session_id": state["session_id"],
            "status": "ok", "state_version": state["state_version"], "payload": {},
        })
        cancelled, _ = self._receive()
        self._assert_error(cancelled, "cancelled", question["request_id"])
        self.assertTrue(self._file("hold_generation").exists())
        self.assertFalse(self._file("finished_generation").exists())

        self._release()
        # Completion of a subsequent generation also drains the older worker's completion.
        next_question = self._question(state)
        proposal = self._send(next_question)
        self.assertEqual((proposal["request_id"], proposal["status"]), (next_question["request_id"], "proposed"))
        self._assert_no_late_reply()
        self.assertEqual(self._game("get_state", session_id=state["session_id"]), state)
        history = self._send(self._at("get_history", state, {"before_turn": None}))
        self.assertEqual(history["payload"], {"entries": [], "next_before_turn": None})

    def test_close_replace_and_shutdown_invalidate_a_blocked_worker(self):
        for command in ("close_game", "new_game", "shutdown"):
            with self.subTest(command=command):
                state = self._start()
                request = self._question(state)
                self._hold(request)
                handoff = self._at(command, state) if command == "close_game" else self._request(command)
                response = self._send(handoff)
                self.assertEqual(response["status"], "ok")
                if command == "shutdown":
                    self.assertEqual(self.child.wait(timeout=2), 0)
                    self.assertIsNone(self.lines.get(timeout=2))
                    return
                cancelled, _ = self._receive()
                self._assert_error(cancelled, "cancelled", request["request_id"])
                fresh = response["payload"] if command == "new_game" else self._game("new_game")
                self._release()
                self._assert_no_late_reply()
                old_state = self._at("get_state", state)
                self._assert_error(self._send(old_state), "session_mismatch", old_state["request_id"])
                self.assertEqual(self._send(self._at("get_state", fresh))["payload"], fresh)
                for path in ("entered_generation", "finished_generation"):
                    self._file(path).unlink()

    def test_candidate_cancel_and_commit_obey_acceptance_order_for_both_phases(self):
        for deduction in (False, True):
            for cancel_first in (False, True):
                with self.subTest(deduction=deduction, cancel_first=cancel_first):
                    state = self._start()
                    if deduction:
                        state, request = self._deduction_ready(state)
                        candidate = self._send(request)["payload"]
                        state = candidate["state"]
                        target = {"proposal_id": candidate["proposal_id"]}
                    else:
                        pending = self._propose(self._question(state))
                        target = pending["payload"]
                    suffix = "deduction" if deduction else "turn"
                    cancel = self._at("cancel_" + suffix, state, target)
                    commit = self._at("commit_" + suffix, state, target)
                    if cancel_first:
                        self.assertEqual(self._send(cancel)["status"], "ok")
                        error = self._send(commit)
                        self._assert_error(error, "state_conflict" if deduction else "proposal_mismatch",
                                           commit["request_id"])
                        recovery = self._send(self._at("get_state", state, {"recover": True}))["payload"]
                        self.assertNotIn("ending", recovery)
                        self.assertEqual(recovery["state"]["turn_count"], 0)
                    else:
                        result = self._send(commit)
                        self._assert_error(self._send(cancel), "state_conflict", cancel["request_id"])
                        self.assertEqual(self._send(commit), result)
                        self.assertEqual(self._send(self._at("get_state", state, {"recover": True}))["payload"],
                                         result["payload"])

    def test_dropped_commit_responses_are_idempotent_and_state_can_be_recovered(self):
        state = self._start()
        turn = self._propose(self._question(state))
        visible = self._send(self._at("get_state", state, {"recover": True}))["payload"]
        self.assertEqual(visible, {"state": state, "reply_text": None})
        self._verify_lost_commit(turn, state)
        state = self._send(self._at("get_state", state))["payload"]
        history = self._send(self._at("get_history", state, {"before_turn": None}))["payload"]["entries"]
        self.assertEqual(len(history), 1)
        self.assertEqual((history[0]["turn"], history[0]["question"]), (1, "ask_key"))
        recovery = self._send(self._at("get_state", state, {"recover": True}))["payload"]
        self.assertEqual(recovery["state"], state)
        self.assertEqual(recovery["reply_text"], history[0]["reply"])
        self.assertEqual([clue["id"] for clue in recovery["state"]["clues"]], ["CL-001", "CL-002"])
        _, request = self._deduction_ready(state)
        evaluation = self._send(request)["payload"]
        self.assertEqual(self._send(self._at("get_state", evaluation["state"], {"recover": True}))["payload"],
                         {"state": evaluation["state"]})
        deduction = self._at("commit_deduction", evaluation["state"], {"proposal_id": evaluation["proposal_id"]})
        self._verify_lost_commit(deduction, evaluation["state"])
        result = self._send(deduction)["payload"]
        self.assertEqual((result["score"], result["ending"]["outcome"]), (25, "unresolved"))
        self.assertEqual(result["state"]["turn_count"], 1)

    def _verify_lost_commit(self, request, original):
        flag = self._file("lose_commit_response")
        flag.touch()
        self._send_without_waiting(request)
        self._assert_no_late_reply()
        self._send_without_waiting(request)
        recovery, _ = self._receive_after_state_request(original)
        self.assertEqual(recovery["state_version"], original["state_version"] + 1)
        self._assert_no_late_reply()
        flag.unlink()
        replay = self._send(request)
        self.assertEqual(recovery["payload"], replay["payload"])
        requests = self._file("commit_requests.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual([json.loads(line) for line in requests[-3:]], [request] * 3)

    def _receive_after_state_request(self, original):
        return self._exchange(json.dumps(self._at("get_state", original, {"recover": True})).encode("utf-8"))

    def test_worker_death_requires_fresh_session(self):
        state = self._start()
        self._hold(self._question(state))
        self.child.kill()
        self.child.wait(timeout=2)
        self.assertIsNone(self.lines.get(timeout=2))
        self._reap()
        self._spawn({**{key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR") if key in os.environ},
                     "VOICEMYSTERY_ALLOW_REAL_API": "0"})
        fresh = self._game("new_game")
        self.assertNotEqual(fresh["session_id"], state["session_id"])
        old_state = self._at("get_state", state)
        self._assert_error(self._send(old_state), "session_mismatch", old_state["request_id"])

_AIC06_WORKER = _DEDUCTION_WORKER.rsplit("raise SystemExit", 1)[0] + """
class ContradictingProvider(Provider):
    def generate(self, request):
        if request.role is LLMRole.INTENT_ANALYZER:
            return ProviderResult(request.request_id, ResultStatus.SUCCESS, json.dumps(dict(
                intent_ids={
                    "売却の資料": ["ask_sale"], "鍵の資料と矛盾する返信": ["ask_key"],
                }.get(json.loads(request.prompt)["question"], []),
                referenced_clue_ids=[], interaction_style='neutral', confidence=1,
            )))
        question = json.loads(request.prompt)["question"]
        reply = dict(reply_text="18:00には書斎の扉は施錠されていませんでした",
                     used_fact_ids=[], used_testimony_ids=[], expression="normal")
        if question == "資料付きの質問":
            reply = dict(mode="cite", used_fact_ids=["FT-002"], used_testimony_ids=[],
                         reply_text=reply["reply_text"])
        if question == "鍵の資料と矛盾する返信":
            reply["used_fact_ids"] = ["FT-004"]
        if question == "確定済み資料":
            reply = dict(mode="cite", used_fact_ids=["FT-002", "FT-001"], used_testimony_ids=["TS-002"])
        if question in ("未知ID", "未許可ID", "未許可証言"):
            fact_ids = {"未知ID": ["FT-999"], "未許可ID": ["FT-007"], "未許可証言": []}[question]
            reply = dict(mode="cite", used_fact_ids=fact_ids,
                         used_testimony_ids=["TS-003"] if question == "未許可証言" else [])
        if question in ("資料不足", "売却の資料"):
            reply = dict(mode="insufficient", used_fact_ids=[], used_testimony_ids=[])
        return ProviderResult(request.request_id, ResultStatus.SUCCESS, json.dumps(reply))

raise SystemExit(session_ipc.main(TextConversation(ContradictingProvider())))
"""


class GroundedReplyIPCTests(_SessionIPCProcess):
    worker = ["-c", _AIC06_WORKER, str(_ROOT)]

    def test_contradicting_free_text_is_rejected_even_with_an_allowed_fact(self):
        for question in ("扉の状態について", "資料付きの質問", "鍵の資料と矛盾する返信"):
            with self.subTest(question=question):
                briefing = self._game("new_game")
                sid = briefing["session_id"]
                before = self._game("start_investigation", session_id=sid, expected_state_version=0)
                request = self._request("investigate", session_id=sid, expected_state_version=1,
                                        payload={"text": question})
                response = self._send(request)
                self._assert_error(response, "reply_invalid", request["request_id"])
                self.assertEqual(self._game("get_state", session_id=sid), before)
                history = self._send(self._request("get_history", session_id=sid, expected_state_version=1,
                                                   payload={"before_turn": None}))["payload"]
                self.assertEqual(history["entries"], [])


    def test_app_renders_citations_and_reuses_the_confirmed_text_for_history_and_recovery(self):
        briefing = self._game("new_game")
        sid = briefing["session_id"]
        state = self._game("start_investigation", session_id=sid, expected_state_version=0)

        def send_at(command, payload=None):
            return self._request(command, session_id=sid,
                                 expected_state_version=None if command == "get_state" else state["state_version"],
                                 payload=payload or {})

        def question(text):
            return send_at("investigate", {"text": text})

        state = self._investigate(question("売却の資料"))["payload"]["state"]
        self.assertEqual([item["id"] for item in state["clues"]], ["CL-001", "CL-004"])
        confirmed = state
        def get_history():
            return self._send(send_at("get_history", {"before_turn": None}))["payload"]["entries"]

        history = get_history()
        for raw in ("未知ID", "未許可ID", "未許可証言"):
            request = question(raw)
            self._assert_error(self._send(request), "reply_invalid", request["request_id"])
        proposal = self._propose(question("確定済み資料"))
        cancel = dict(proposal, command="cancel_turn", request_id=str(uuid4()))
        self.assertEqual(self._send(cancel)["status"], "ok")
        self._assert_error(self._send(proposal), "proposal_mismatch", proposal["request_id"])
        self.assertEqual(self._game("get_state", session_id=sid), confirmed)
        self.assertEqual(get_history(), history)

        proposal = self._propose(question("確定済み資料"))
        result = self._send(proposal)
        self.assertEqual(result["status"], "ok")
        testimony = _CASE["testimonies"][1]["canonical_text"]
        expected = "\n\n".join((_CASE["facts"][0]["canonical_text"], _LOCK_FACT, f"エレナの証言「{testimony}」"))
        self.assertEqual(result["payload"]["reply_text"], expected)
        self.assertEqual(self._send(proposal), result)
        state = result["payload"]["state"]
        self.assertEqual(state, dict(confirmed, state_version=3, turn_count=2))
        self.assertEqual(get_history()[-1]["reply"], expected)
        recovery = self._send(send_at("get_state", {"recover": True}))
        self.assertEqual(recovery["payload"], result["payload"])
        final = self._investigate(question("資料不足"))["payload"]
        self.assertEqual(final["reply_text"], INSUFFICIENT_MATERIALS_REPLY)
        self.assertEqual(final["state"]["clues"], confirmed["clues"])


def _generated_worker(root):
    """Trusted test bootstrap, never selected by an IPC command."""
    from contextlib import nullcontext
    from bridge import session_ipc
    from bridge.provider_contract import LLMRole
    from bridge.text_conversation import TextConversation
    from game.scenario_store import ScenarioStore
    from tests.fakes.fake_llm import FakeLLM
    from tests.unit.test_generated_scenario_validation import _fixture
    from tests.unit.test_scenario_generation_pipeline import _reviews, _success
    from tests.unit.test_text_conversation import _analysis, _success as reply

    cases = FakeLLM({
        LLMRole.SCENARIO_GENERATOR: [_success(_fixture(number).decode()) for number in ("002", "003")]
        + [_success("{")] * 4,
        LLMRole.SCENARIO_REVIEWER: _reviews("002") + _reviews("003"),
    })
    conversation = FakeLLM({
        LLMRole.INTENT_ANALYZER: [_analysis("ask_key_record"), _analysis("ask_audit_records")],
        LLMRole.CHARACTER_RESPONDER: [reply(), reply()],
        LLMRole.DEDUCTION_ANALYZER: [_success(json.dumps(dict(
            actor="owner", method="main_key", motive="conceal_secret", location="locked_box",
        )))],
    })
    return session_ipc.main(TextConversation(conversation), store=ScenarioStore(root),
                            open_provider=lambda: nullcontext(cases))


class GeneratedGameIPCTests(_SessionIPCProcess):
    worker = ["-c", """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from tests.integration.test_session_ipc import _generated_worker
raise SystemExit(_generated_worker(Path.cwd() / "generated"))
""", str(_ROOT)]

    def assert_rejected(self, response, code, request_id=None):
        self.assertTrue(response["request_id"])
        self._assert_error(response, code, request_id or response["request_id"])

    def generate(self, conditions=None):
        return self._game("new_generated_game", payload={"conditions": conditions or {}})

    def at(self, state, command, **payload):
        return self._request(command, session_id=state["session_id"],
                             expected_state_version=state["state_version"], payload=payload)

    def test_generated_play_and_reload(self):
        fixed = self._game("new_game")
        self._send(self.at(fixed, "close_game"))
        game = self.generate({"actor": "主人"})
        self.assertEqual(set(game), _PUBLIC)
        self.assertEqual((game["scenario_id"], game["phase"], game["state_version"]), ("CASE-002", "BRIEFING", 0))
        self.assertEqual(game["clues"], [])
        self.assertNotIn("truth", json.dumps(game))
        self.assert_rejected(self._send(self.at(game, "get_hint")), "invalid_phase")
        state = self._send(self.at(game, "start_investigation"))["payload"]
        hint = self._send(self.at(state, "get_hint"))
        self.assertEqual(set(hint["payload"]), {"kind", "text"})
        self.assertEqual(hint["state_version"], state["state_version"])
        self.assertEqual(self._game("get_state", session_id=state["session_id"]), state)
        self.assertEqual(self._send(self.at(state, "get_history", before_turn=None))["payload"]["entries"], [])
        for question in ("鍵の記録は？", "監査記録は？"):
            proposal = self._propose(self.at(state, "investigate", text=question))
            self.assert_rejected(self._send(self.at(state, "get_hint")), "proposal_pending")
            state = self._send(proposal)["payload"]["state"]
        self.assertEqual(len(state["clues"]), 3)
        self.assertEqual(len(self._send(self.at(state, "get_history", before_turn=None))["payload"]["entries"]), 2)
        state = self._send(self.at(state, "start_deduction"))["payload"]
        evaluation = self._send(self.at(state, "evaluate_deduction", actor="主人", method="本鍵",
                                        motive="秘密の隠蔽", location="鍵付きの箱"))["payload"]
        result = self._send(self.at(evaluation["state"], "commit_deduction",
                                    proposal_id=evaluation["proposal_id"]))["payload"]
        self.assertEqual((result["score"], result["ending"]["outcome"]), (100, "complete"))
        self._send(self.at(result["state"], "close_game"))
        second = self.generate()
        self.assertEqual(second["scenario_id"], "CASE-003")
        self._send(self.at(second, "close_game"))
        loaded = self._game("load_generated_game", payload={"case_id": "CASE-002"})
        self.assertNotEqual(game["session_id"], loaded["session_id"])
        self.assertEqual(dict(loaded, session_id=game["session_id"]), game)
        self.assert_rejected(self._send(self.at(game, "get_hint")), "session_mismatch")

    def test_invalid_inputs_and_duplicate_ids(self):
        for conditions in (None, [], {"actor": " "}, {"actor": "a" * 61}, {"actor": 3},
                           {"unknown": "value"}, {"method": "a\nb"}):
            self.assert_rejected(self._send(self._request("new_generated_game",
                                                       payload={"conditions": conditions})), "invalid_request")
        for case in ("CASE-001", "CASE-000", "../CASE-002", "CASE-２１２", None):
            self.assert_rejected(self._send(self._request("load_generated_game",
                                                       payload={"case_id": case})), "invalid_request")
        for extra in ("path", "raw_json", "provider", "candidate"):
            self.assert_rejected(self._send(self._request("new_generated_game",
                                                       payload={"conditions": {}, extra: "x"})), "invalid_request")
        request = self._request("new_generated_game", payload={"conditions": {}})
        wire = json.dumps(request).replace('"conditions": {}', '"conditions": {"actor":"a","actor":"b"}')
        self.assert_rejected(self._exchange(wire.encode())[0], "invalid_request")
        self.assert_rejected(self._send(dict(request, request_id="bad id")), "invalid_request")
        self.assertEqual(self._send(request)["status"], "ok")
        self.assert_rejected(self._send(request), "request_conflict")
        self.assert_rejected(self._send(self._request("load_generated_game", payload={"case_id": "CASE-999"})),
                           "stored_scenario_invalid")

    def fallback(self):
        self.generate()
        self.generate()
        request = self._request("new_generated_game", payload={"conditions": {}})
        notice = self._send(request)
        self.assertEqual((notice["status"], notice["request_id"], notice["session_id"], notice["state_version"]),
                         ("fallback", request["request_id"], None, None))
        self.assertEqual(notice["payload"], {"code": "scenario_generation_fallback",
                                             "text": "シナリオの生成に失敗したため、固定事件に切り替えます。"})
        return request["request_id"]

    def test_fallback_acknowledged(self):
        target = self.fallback()
        receipt = self._send(self._request("acknowledge_fallback", payload={"target_request_id": target,
                                                                            "displayed": True}))
        self.assertEqual(receipt["status"], "ok")
        terminal = self._receive()[0]
        self.assertEqual((terminal["request_id"], terminal["payload"]["scenario_id"]), (target, "CASE-001"))

    def test_fallback_rejected(self):
        target = self.fallback()
        self._send(self._request("acknowledge_fallback", payload={"target_request_id": target, "displayed": False}))
        self.assert_rejected(self._receive()[0], "fallback_notification_failed", target)

    def test_fallback_cancelled(self):
        target = self.fallback()
        self._send(self._request("cancel_game_start", payload={"target_request_id": target}))
        self.assert_rejected(self._receive()[0], "cancelled", target)

    def test_stale_fallback_acknowledgement(self):
        target = self.fallback()
        self.assert_rejected(self._send(self._request("acknowledge_fallback",
                           payload={"target_request_id": "old", "displayed": True})), "request_conflict")
        self.assert_rejected(self._receive()[0], "fallback_notification_failed", target)

    def test_malformed_fallback_acknowledgement(self):
        target = self.fallback()
        request = self._request("acknowledge_fallback", payload={"target_request_id": target, "displayed": 1})
        self.assert_rejected(self._send(request), "invalid_request", request["request_id"])
        self.assert_rejected(self._receive()[0], "fallback_notification_failed", target)

    def test_corrupt_saved_case_preserves_session(self):
        game = self.generate()
        directory = self.worker_directory / "generated" / "CASE-002"
        for name in ("manifest.json", "scenario.json"):
            with self.subTest(name=name):
                path = directory / name
                original = path.read_bytes()
                path.write_bytes(b"{}")
                request = self._request("load_generated_game", payload={"case_id": "CASE-002"})
                self.assert_rejected(self._send(request), "stored_scenario_invalid", request["request_id"])
                self.assertEqual(self._game("get_state", session_id=game["session_id"]), game)
                self.assertEqual(path.read_bytes(), b"{}")
                path.write_bytes(original)

    def test_disconnect_during_notice(self):
        self.fallback()
        self.child.stdin.close()
        self.assertEqual(self.child.wait(timeout=3), 0)


class FallbackTimeoutTests(_SessionIPCProcess):
    worker = ["-c", """
import sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
from bridge import session_ipc
from tests.integration.test_session_ipc import _generated_worker
with patch.object(session_ipc, "_NOTICE_TIMEOUT", 0):
    raise SystemExit(_generated_worker(Path.cwd() / "generated"))
""", str(_ROOT)]

    def test_unanswered_notice_does_not_commit(self):
        for number in ("002", "003"):
            game = self._game("new_generated_game", payload={"conditions": {}})
            self.assertEqual(game["scenario_id"], f"CASE-{number}")
        request = self._request("new_generated_game", payload={"conditions": {}})
        notice = self._send(request)
        self.assertEqual((notice["status"], notice["request_id"]), ("fallback", request["request_id"]))
        self._assert_error(self._receive()[0], "fallback_notification_failed", request["request_id"])
        self.assertEqual(self._game("get_state", session_id=game["session_id"]), game)


class DisabledGenerationTests(_SessionIPCProcess):
    def test_disabled_before_generation(self):
        request = self._request("new_generated_game", payload={"conditions": {}})
        self._assert_error(self._send(request), "generation_disabled", request["request_id"])
        self.assertEqual(self._game("new_game")["scenario_id"], "CASE-001")


class GameStartRaceTests(unittest.TestCase):
    def setUp(self):
        from contextlib import nullcontext
        from bridge import session_ipc
        from game.scenario_store import ScenarioStore
        from tests.fakes.scripted_response import ResponseGate
        from tests.unit.test_scenario_game_start import _provider

        self.gate = ResponseGate()
        self.fake = _provider(gate=self.gate)
        self.events = Queue()
        self.controller = session_ipc._Controller(
            None, self.events, store=ScenarioStore(Path(self.enterContext(TemporaryDirectory())) / "generated"),
            open_provider=lambda: nullcontext(self.fake),
        )
        self.addCleanup(self.controller.worker.join, 3)
        self.addCleanup(self.controller.stop)
        self.addCleanup(self.gate.close)
        self.request = _SessionIPCProcess._request("new_generated_game", payload={"conditions": {}})
        self.cancel = _SessionIPCProcess._request("cancel_game_start",
                                                   payload={"target_request_id": self.request["request_id"]})
        self.assertIsNone(self.send(self.request))
        self.assertTrue(self.gate.wait_until_started())

    def send(self, request):
        from bridge import session_ipc
        return session_ipc._handle(self.controller, json.dumps(request).encode())[0]

    def completion(self):
        event, value = self.events.get(timeout=3)
        self.assertEqual(event, "completion")
        return value

    def test_cancel_before_completion_and_late_delivery(self):
        self.assertEqual(self.send(self.request)["payload"]["code"], "request_conflict")
        other = dict(self.request, request_id="other")
        self.assertEqual(self.send(other)["payload"]["code"], "generation_busy")
        self.assertEqual(self.send(self.cancel)["status"], "ok")
        self.assertEqual(self.send(other)["payload"]["code"], "request_conflict")
        self.gate.release()
        result = self.controller.complete(*self.completion())
        self.assertEqual(result["payload"]["code"], "cancelled")
        self.assertEqual(self.fake.call_count, 1)
        self.assertEqual(self.send(_SessionIPCProcess._request("new_game"))["status"], "ok")

    def test_cancel_after_commit_keeps_success(self):
        self.gate.release()
        value = self.completion()
        self.assertEqual(self.send(self.cancel)["status"], "ok")
        result = self.controller.complete(*value)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(self.controller.manager.get_state(result["session_id"]), result["payload"])
        self.assertIsNone(self.controller.complete(*value))
        self.assertEqual(self.send(self.cancel)["payload"]["code"], "request_conflict")
