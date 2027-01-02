"""R14 offline checks. Only temporary grants, Fake responses and isolated stores."""

from contextlib import nullcontext
from dataclasses import replace
from hashlib import sha256
import json
import os
import subprocess
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

from bridge import private_diagnostics, session_ipc, trial_control as tc
from bridge.provider_contract import LLMRole, ResultStatus
from bridge.text_conversation import FrameworkTextProvider, TextConversation
from game.scenario_generation import ScenarioGenerationError, ScenarioGenerationRequest
from game.scenario_generation_pipeline import run_scenario_generation
from game.scenario_prose import METHOD, complete_prose, prepare_prose
from game.scenario_store import ScenarioStore
from tests.fakes.fake_llm import FakeLLM
from tests.fakes.scripted_response import ScriptedResponse
from tests.unit.test_scenario_generation_pipeline import (
    _CLEAR, _OK, _leak, _response as verdict, _success, _unfair,
)
from tests.unit.test_scenario_prose import _encode, _response
from tests.unit.test_scenario_semantic_review import _bad, _finding
from tests.unit.test_trial_control import _config, _next_scope, _response as fw_response


def _inputs():
    request = ScenarioGenerationRequest("parent", "CASE-002")
    prepared = prepare_prose(request)
    raw = _encode(_response(prepared))
    result = complete_prose(prepared, request.request_id, raw)
    case = result.validated.scenario_data()
    fair = dict(verdict="fair", findings=[],
                route=[dict(intent_id=item["id"], basis=[f"clues:CL-{i:03d}"])
                       for i, item in enumerate(case["intents"], 1)],
                deductions={key: dict(answer_id=case["truth"][key + "_id"], clue_ids=rule["evidence_clue_ids"])
                            for key, rule in case["deduction_rules"].items()})
    return prepared, raw, result, [_OK, verdict(fair), _success(_CLEAR)]


class ProseIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.store = ScenarioStore(self.folder / "generated")
        self.prepared, self.raw, self.result, self.reviews = _inputs()
        self.enterContext(patch("socket.socket", side_effect=AssertionError("offline only")))
        self.enterContext(patch.dict(os.environ, {"VOICEMYSTERY_ALLOW_REAL_API": "1"}))

    def fake(self, text=None, reviews=None):
        return FakeLLM({LLMRole.SCENARIO_GENERATOR: [_success(self.raw.decode() if text is None else text)],
                        LLMRole.SCENARIO_REVIEWER: self.reviews if reviews is None else reviews})

    def trial(self, *, private=False):
        directory, env, old = _next_scope(self, self.folder, consume=False)
        authority, ledger = self.folder / "trial-authority", self.folder / "external"
        # The fixture has no official R11 evidence. Exercise the real scope, receipt and log checks.
        self.enterContext(patch.object(tc, "_verify_r11", return_value=["used-id"]))
        scope = json.loads((authority / "VM-6l-P2-batch.approval.json").read_bytes())
        scope.update(format="VM-P2-prose-v1", method=METHOD, skeleton_version="study-transfer-v1",
                     private_diagnostics=private, previous_sha256=tc._R11_LOGS[-1],
                     schema_sha256=tc.PROSE_FORMAT_SHA256, assets=tc._asset_pins(METHOD),
                     trial_ids=["fake-prose"], total_limit=4, max_additional_nano_usd=33_504_000)
        data = tc._canonical(scope)
        digest = sha256(data).hexdigest()
        (authority / "VM-6l-P2-batch.approval.json").unlink()
        (ledger / "VM-6l-P2-batch.registration.json").unlink()
        (authority / "VM-6l-P2-prose.approval.json").write_bytes(data)
        (ledger / "VM-6l-P2-prose.registration.json").write_bytes(
            tc._canonical(dict(scope, approval_sha256=digest, status="REGISTERED_UNUSED")))
        grant = replace(old, method=METHOD, private_diagnostics=private, trial_id="fake-prose",
                        approval_sha256=digest, previous_sha256=tc._R11_LOGS[-1])
        with self.assertRaises(ValueError):
            tc._verify_scope(replace(grant, private_diagnostics=not private), consumed=False)
        tc.consume_p2_approval(grant, operator="offline")
        control = tc.TrialControl.from_environment(env, _config(), continuation=grant)
        self.addCleanup(control.close)
        self.log = directory / tc._log_name(1, grant)
        self.private = self.folder / "private"
        self.private.mkdir(mode=0o700)
        self.enterContext(patch.object(private_diagnostics, "_root", return_value=self.private))
        if os.name == "nt" and private:
            # Provision just the temporary directory, then run the real ACL checks.
            system = Path(os.environ["SystemRoot"])
            script = """
$ErrorActionPreference = 'Stop'
$id = [Security.Principal.WindowsIdentity]::GetCurrent().User
$acl = [Security.AccessControl.DirectorySecurity]::new()
$acl.SetAccessRuleProtection($true,$false)
$acl.SetOwner($id)
$acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
    $id,'FullControl','ContainerInherit,ObjectInherit','None','Allow'))
Set-Acl -LiteralPath $env:VM_DIAGNOSTIC_PATH -AclObject $acl
"""
            subprocess.run([str(system / "System32/WindowsPowerShell/v1.0/powershell.exe"),
                            "-NoProfile", "-NonInteractive", "-Command", script],
                           env={"SystemRoot": str(system), "VM_DIAGNOSTIC_PATH": str(self.private)},
                           check=True, capture_output=True, timeout=15)
        return control

    def test_provenance_and_no_fallback(self):
        fake = self.fake()
        outcome = run_scenario_generation(self.prepared.skeleton.request, lambda: nullcontext(fake), method=METHOD)
        self.assertIs(outcome.candidate.raw_json, outcome.prose.candidate.raw_json)
        self.assertEqual(outcome.prose.response_bytes, self.raw)
        self.assertEqual(outcome.prose.request_id, outcome.trial_request.request_id)
        self.assertEqual(outcome.prose.candidate_sha256, self.result.candidate_sha256)
        self.assertEqual([call.method for call in fake.calls], [METHOD, None, None, None])
        for method in ("anything", METHOD):
            bad = self.fake("{}")
            with self.assertRaises(ScenarioGenerationError):
                self.store.generate_and_adopt("parent", {}, lambda: nullcontext(bad), method=method)
            self.assertEqual(bad.call_count, int(method == METHOD))
        self.assertFalse(list(self.store._root.rglob("*.json")))

    def test_skeleton_rejected_before_provider(self):
        provider = Mock()
        with patch("game.scenario_prose.build_skeleton", side_effect=ScenarioGenerationError("invalid_timeline")):
            with self.assertRaises(ScenarioGenerationError):
                self.store.generate_and_adopt("parent", {}, provider, method=METHOD)
        provider.assert_not_called()

    def test_review_stops(self):
        for index, rejection in enumerate((
                _success(_bad(_finding("facts:FT-001"))), verdict(_unfair()), verdict(_leak("public_overview")))):
            with self.subTest(stage=index):
                fake = self.fake(reviews=self.reviews[:index] + [rejection])
                rows = []
                with self.assertRaises(ScenarioGenerationError):
                    self.store.generate_and_adopt("parent", {}, lambda: nullcontext(fake), method=METHOD,
                                                  observe=lambda **row: rows.append(row))
                self.assertEqual(rows[-1]["code"], ("semantic_inconsistency", "fairness_violation",
                                                   "scenario_disclosure_violation")[index])
                self.assertEqual(fake.call_count, index + 2)
                self.assertFalse(list(self.store._root.rglob("*.json")))

    def test_ipc_factory_reserve_review_save_and_reload(self):
        control = self.trial()
        provider = FrameworkTextProvider(config=_config(), trial=control)
        fw = Mock()
        session = fw.create_text_chat_session.return_value
        session.ask_result.side_effect = [fw_response(item.value) for item in [_success(self.raw.decode()), *self.reviews]]
        self.enterContext(patch.object(provider._runtime, "_load_framework", return_value=fw))
        self.enterContext(patch.object(provider._runtime, "verify_loaded_origins"))
        events = Queue()
        controller = session_ipc._Controller(TextConversation(provider), events, trial=control, store=self.store,
                                             voice_config=_config(), open_provider=lambda: nullcontext(provider))
        self.addCleanup(controller.worker.join, 3)
        self.addCleanup(controller.stop)
        self.assertIsNone(controller.start_game("parent", "new_generated_game", {"conditions": {}}))
        event, value = events.get(timeout=10)
        self.assertEqual(event, "completion")
        controller.complete(*value)
        self.assertEqual(control.calls, 20)
        calls = fw.create_text_chat_session.call_args_list
        self.assertEqual(len(calls), 4)
        self.assertEqual(calls[0].kwargs["structured_output"], self.prepared.options())
        self.assertTrue(all("structured_output" not in call.kwargs for call in calls[1:]))
        self.assertEqual([call.kwargs["max_output_tokens"] for call in calls], [8192, 2048, 2048, 2048])
        prompts = [call.args[0] for call in session.ask_result.call_args_list]
        self.assertEqual(prompts[0], self.prepared.prompt)
        rows = list(map(json.loads, self.log.read_bytes().splitlines()))
        self.assertEqual([row["input_estimate"] for row in rows if row["event"] == "reserved"],
                         [self.prepared.input_estimate, *map(tc.estimate_input, prompts[1:])])
        self.assertEqual(self.store.load_adopted("CASE-002").raw_json, self.result.candidate.raw_json)
        self.assertEqual(control._stop_reason, "diagnostic_completed")
        self.assertEqual(control.remaining, 401_783_250 - sum(
            row["reserved_nano_usd"] for row in rows if row["event"] == "reserved"))
        self.assertEqual([row["stage"] for row in rows if row["event"] == "validation"],
                         ["generation", "structure", "references_assets_constraints", "reachability",
                          "semantic", "fairness", "disclosure"])
        self.assertFalse(list(self.private.iterdir()))
        self.assertNotIn(self.result.validated.scenario_data()["metadata"]["title"], str(rows))

    def test_private_rejection_and_cleanup(self):
        control = self.trial(private=True)
        self.assertTrue(control.begin_case(None, Event()))
        rejection = _bad(_finding("facts:FT-001")).replace("facts:", r"facts\u003a")
        fake = self.fake(reviews=[_success(rejection)])
        provider = FrameworkTextProvider(config=_config(), trial=control)
        with patch.object(provider, "_ask", side_effect=lambda request, **kw: fw_response(fake.generate(request).value)):
            with self.assertRaises(ScenarioGenerationError):
                self.store.generate_and_adopt("parent", {}, lambda: nullcontext(provider), method=METHOD,
                                              observe=control.validation, control=control)
        self.assertEqual(fake.call_count, 2)
        self.assertTrue(control.stopped)
        self.assertFalse(list(self.store._root.rglob("*.json")))
        body = json.loads((self.private / "fake-prose/rejection.json").read_bytes())
        self.assertEqual(body["code"], "semantic_inconsistency")
        self.assertEqual(body["entries"][0]["request_id"], body["request_id"])
        self.assertEqual(body["entries"][1]["request_id"], body["request_id"])
        self.assertEqual(body["entries"][2]["request_id"], fake.calls[1].request_id)
        self.assertEqual(body["findings"], json.loads(rejection)["findings"])
        self.assertEqual([x["raw"].encode() for x in body["entries"]],
                         [self.raw, self.result.candidate.raw_json, rejection.encode()])
        for item in body["entries"]:
            self.assertEqual(item["sha256"], sha256(item["raw"].encode()).hexdigest())
        self.assertNotIn(b"FT-001", self.log.read_bytes())
        with self.assertRaises(ValueError):
            private_diagnostics.delete_rejection("fake-prose")
        private_diagnostics.delete_rejection("fake-prose", reviewed=True)
        self.assertFalse(list(self.private.iterdir()))

    def test_private_write_failure_stops(self):
        control = self.trial(private=True)
        self.assertTrue(control.begin_case(None, Event()))
        fake = self.fake("{}")
        provider = FrameworkTextProvider(config=_config(), trial=control)
        with (patch.object(private_diagnostics, "_exclusive", side_effect=OSError),
              patch.object(provider, "_ask", side_effect=lambda request, **kw: fw_response(fake.generate(request).value)),
              self.assertRaisesRegex(ScenarioGenerationError, "diagnostic_unavailable")):
            self.store.generate_and_adopt("parent", {}, lambda: nullcontext(provider), method=METHOD,
                                          observe=control.validation, control=control)
        self.assertTrue(control.stopped)
        self.assertEqual(fake.call_count, 1)
        self.assertFalse(list(self.store._root.rglob("*.json")))

    def test_prose_scope_rejects_tampering(self):
        control = self.trial()
        self.assertTrue(control.begin_case(None, Event()))
        request = replace(self.prepared.llm_request(), prompt="altered")
        ask = Mock()
        self.assertIsNone(control.call(request, _config(), ask))
        self.assertEqual(control._stop_reason, "approval_mismatch")
        self.assertEqual(control.calls, 16)
        ask.assert_not_called()

    def test_unapproved_and_wrong_method(self):
        provider = FrameworkTextProvider(config=_config())
        with patch.object(provider, "_ask") as ask:
            self.assertIs(provider.generate(self.prepared.llm_request()).status, ResultStatus.PROVIDER_ERROR)
            ask.assert_not_called()
        control = self.trial()
        self.assertTrue(control.begin_case(None, Event()))
        ask = Mock()
        request = replace(self.prepared.llm_request(), method=None, prose_envelope=None)
        self.assertIsNone(control.call(request, _config(), ask))
        self.assertEqual(control.calls, 16)
        ask.assert_not_called()

    def test_schema_pin_and_limit(self):
        options = self.prepared.options()
        self.assertEqual(tc.generator_input(self.prepared.prompt, options, METHOD), self.prepared.input_estimate)
        with self.assertRaises(ValueError):
            tc.generator_input(self.prepared.prompt, options)
        with self.assertRaisesRegex(ValueError, "input_limit"):
            tc.generator_input("x" * 16000, options, METHOD)
        options["schema"]["required"].reverse()
        with self.assertRaises(ValueError):
            tc.generator_input(self.prepared.prompt, options, METHOD)

    def test_budget_rejects_before_send(self):
        control = self.trial()
        self.assertTrue(control.begin_case(None, Event()))
        control.remaining = 1
        ask = Mock()
        self.assertIsNone(control.call(self.prepared.llm_request(), _config(), ask))
        self.assertEqual(control._stop_reason, "budget_limit")
        ask.assert_not_called()

    def test_reviewer_input_rejects_before_send(self):
        from bridge.provider_contract import LLMRequest
        control = self.trial()
        self.assertTrue(control.begin_case(None, Event()))
        ask = Mock(return_value=fw_response(self.raw.decode()))
        control.call(self.prepared.llm_request(), _config(), ask)
        request = LLMRequest("review", LLMRole.SCENARIO_REVIEWER, "a" * 13953, case_id="CASE-002")
        self.assertIsNone(control.call(request, _config(), ask))
        self.assertEqual(control._stop_reason, "input_limit")
        self.assertEqual(ask.call_count, 1)

    def test_rejection_without_private_approval(self):
        control = self.trial()
        self.assertTrue(control.begin_case(None, Event()))
        fake = self.fake("{}")
        with self.assertRaises(ScenarioGenerationError):
            self.store.generate_and_adopt("parent", {}, lambda: nullcontext(fake), method=METHOD, control=control)
        self.assertFalse(list(self.private.iterdir()))
        self.assertEqual(control._stop_reason, "diagnostic_rejected")

    def test_private_root_failure_prevents_generation(self):
        control = self.trial(private=True)
        self.assertTrue(control.begin_case(None, Event()))
        provider = Mock()
        with (patch.object(private_diagnostics, "_check", side_effect=PermissionError),
              self.assertRaisesRegex(ScenarioGenerationError, "diagnostic_unavailable")):
            self.store.generate_and_adopt("parent", {}, provider, method=METHOD, control=control)
        provider.assert_not_called()
        self.assertTrue(control.stopped)

    def test_private_secret_never_written(self):
        control = self.trial(private=True)
        self.assertTrue(control.begin_case(None, Event()))
        fake = self.fake('{"api_key":"fixture-secret"}')
        with self.assertRaises(ScenarioGenerationError):
            self.store.generate_and_adopt("parent", {}, lambda: nullcontext(fake), method=METHOD, control=control)
        self.assertFalse(list(self.private.iterdir()))
        self.assertNotIn(b"fixture-secret", self.log.read_bytes())
        self.assertTrue(control.stopped)

    def test_private_reviewer_secret_discards_partial_capture(self):
        control = self.trial(private=True)
        self.assertTrue(control.begin_case(None, Event()))
        fake = self.fake(reviews=[_success('{"authorization":"fixture-secret"}')])
        with self.assertRaises(ScenarioGenerationError):
            self.store.generate_and_adopt("parent", {}, lambda: nullcontext(fake), method=METHOD, control=control)
        self.assertFalse(list(self.private.iterdir()))
        self.assertNotIn(b"fixture-secret", self.log.read_bytes())
        self.assertTrue(control.stopped)

    def test_escaped_credentials_and_uninspectable_json(self):
        for text in (
                r'{"api\u005fkey":"dummy"}', r'{"nested":[{"authoriz\u0061tion":"dummy"}]}',
                r'{"title":"sk\u002dDUMMY1234567"}', r'{"title":"Bearer\u0020dummy"}',
                r'{"title":"fixture\u002dsecret"}', r'{"fixture\u002dsecret":"value"}',
                r'{"title":"\ud800"}', '{"x":NaN}', '{"x":1,"x":2}', '{',
                '[' * 1100 + ']' * 1100):
            with self.subTest(index=len(text)), self.assertRaises(ValueError) as error:
                private_diagnostics.check_response(text, "fixture-secret")
            self.assertEqual(str(error.exception), "unsafe response")
        private_diagnostics.check_response(r'{"title":"\u3042"}', "fixture-secret")

    def test_escaped_generator_rejected_without_capture(self):
        control = self.trial(private=True)
        self.assertTrue(control.begin_case(None, Event()))
        fake = self.fake(r'{"api\u005fkey":"dummy"}')
        with self.assertRaises(ScenarioGenerationError):
            self.store.generate_and_adopt("parent", {}, lambda: nullcontext(fake), method=METHOD, control=control)
        self.assertEqual(fake.call_count, 1)
        self.assertTrue(control.stopped)
        self.assertFalse(list(self.private.iterdir()))
        self.assertFalse(list(self.store._root.rglob("*.json")))
        self.assertNotIn(b"dummy", self.log.read_bytes())

    def test_escaped_active_credential_stops_fw(self):
        control = self.trial(private=True)
        self.assertTrue(control.begin_case(None, Event()))
        provider = FrameworkTextProvider(config=_config(), trial=control)
        fw = Mock()
        session = fw.create_text_chat_session.return_value
        session.ask_result.side_effect = [
            fw_response(self.raw.decode()), fw_response(r'{"verdict":"fixture\u002dsecret","findings":[]}')]
        with (patch.object(provider._runtime, "_load_framework", return_value=fw),
              patch.object(provider._runtime, "verify_loaded_origins"),
              self.assertRaises(ScenarioGenerationError) as error):
            self.store.generate_and_adopt("parent", {}, lambda: nullcontext(provider), method=METHOD, control=control)
        self.assertEqual(session.ask_result.call_count, 2)
        self.assertEqual(control._stop_reason, "provider_error")
        self.assertTrue(control.stopped)
        self.assertFalse(list(self.private.iterdir()))
        self.assertFalse(list(self.store._root.rglob("*.json")))
        self.assertNotIn("fixture-secret", str(error.exception))
        self.assertNotIn(b"fixture", self.log.read_bytes())

    def test_cancel_and_provider_error(self):
        for status in (ResultStatus.CANCELLED, ResultStatus.PROVIDER_ERROR):
            fake = FakeLLM({LLMRole.SCENARIO_GENERATOR: [ScriptedResponse(status)]})
            with self.assertRaises(ScenarioGenerationError):
                self.store.generate_and_adopt("parent", {}, lambda: nullcontext(fake), method=METHOD)
            self.assertEqual(fake.call_count, 1)
            self.assertFalse(list(self.store._root.rglob("*.json")))
