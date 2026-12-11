"""Exercise the real JSON Lines bridge through the active Python executable."""

import json
from pathlib import Path
from queue import Empty, Queue
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from uuid import uuid4

_ROOT = Path(__file__).resolve().parents[2]
_BRIDGE = _ROOT / "bridge" / "session_ipc.py"
_ENVELOPE = {"protocol_version", "request_id", "session_id", "status", "state_version", "payload"}
_PUBLIC = {
    "session_id", "scenario_id", "phase", "state_version", "turn_count", "title", "public_overview",
    "location", "background_asset_id", "character", "clues",
}


class SessionIPCTests(unittest.TestCase):
    def setUp(self):
        elsewhere = self.enterContext(TemporaryDirectory())
        self.child = subprocess.Popen(
            [sys.executable, "-I", "-B", "-u", str(_BRIDGE)], cwd=elsewhere,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        self.lines = Queue()
        self.reader = Thread(target=self._read_lines, daemon=True)
        self.reader.start()
        self.addCleanup(self._reap)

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
        self.child.stdin.write(wire + b"\n")
        self.child.stdin.flush()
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
