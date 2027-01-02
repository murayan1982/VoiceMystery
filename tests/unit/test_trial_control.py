"""Offline trial limits and IPC integration through the existing Fake providers."""

from contextlib import nullcontext
from dataclasses import fields, replace
from hashlib import sha256
import os
import subprocess
import sys
from io import StringIO
import json
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from bridge import session_ipc, trial_control
from bridge.provider_contract import LLMRequest, LLMRole, ResultStatus
from bridge.text_conversation import FrameworkTextProvider, TextConversation
from bridge.trial_control import P2Continuation, TrialControl, generator_input
from game.scenario_generation_prompt import generation_output
from game.scenario_store import ScenarioStore
from tests.fakes.fake_llm import FakeLLM
from tests.fakes.scripted_response import ResponseGate
from tests.unit.test_scenario_game_start import _provider
from tests.unit.test_scenario_generation_pipeline import _success


GEN = LLMRole.SCENARIO_GENERATOR
REVIEW = LLMRole.SCENARIO_REVIEWER
INTENT = LLMRole.INTENT_ANALYZER
REPLY = LLMRole.CHARACTER_RESPONDER
DEDUCTION = LLMRole.DEDUCTION_ANALYZER


def _config(**overrides):
    values = dict(allow_real_api=True, framework_provider="openai", model="gpt-6-luna", explicit_generator_model=True,
                  get_secret=lambda key: "fixture-secret")
    return SimpleNamespace(**(values | overrides))


def _response(text="{}", finish="stop", usage=None):
    return SimpleNamespace(is_completed=True, finish_reason=finish, text=text, usage=usage)


def _next_scope(test, folder, *, consume=True):
    """Synthetic evidence only. Never read the operator's ledger in a test."""
    directory = folder / "trial-control"
    authority = folder / "trial-authority"
    ledger = folder / "external"
    for path in (directory, authority, ledger):
        path.mkdir()
    test.enterContext(patch.object(trial_control, "_p2_directory", return_value=directory))
    test.enterContext(patch.object(trial_control, "_ledger_directory", return_value=ledger))
    old_id = trial_control._R02_ID
    old_scope = dict(trial_id=old_id, case_id="CASE-002", conditions={}, generator_limit=1,
                     reviewer_limit=3, total_limit=4)
    old_approval = trial_control._canonical(old_scope)
    old_pin = sha256(old_approval).hexdigest()
    registration = trial_control._canonical(dict(old_scope, approval_sha256=old_pin))
    prior = {
        "approval": old_approval,
        "registration": registration,
        "external": trial_control._canonical(dict(trial_id=old_id, status="CONSUMED", approval_sha256=old_pin,
                                                  registration_sha256=sha256(registration).hexdigest())),
        "local": trial_control._canonical(dict(scope=old_scope, approval_sha256=old_pin)),
        "log": b"\n".join(trial_control._canonical(row) for row in (
            dict(event="continuation", trial_id=old_id, case_id="CASE-002", adopted=0),
            dict(event="stop", reason="diagnostic_rejected", calls=9, remaining_nano_usd=487096500),
        )) + b"\n",
    }
    for name, path in (
        ("approval", authority / "VM-6l-P2-R02.approval.json"),
        ("registration", ledger / f"{old_id}.registration.json"),
        ("external", ledger / f"{old_id}.consumed.json"),
        ("local", authority / "VM-6l-P2-R02.consumed"),
        ("log", directory / "VM-6l-P2.jsonl"),
    ):
        path.write_bytes(prior[name])
    pins = {key: sha256(data).hexdigest() for key, data in prior.items()}
    test.enterContext(patch.object(trial_control, "_R02_SHA256", pins))
    previous = pins["log"]
    r05 = dict(format="VM-P2-next-v1", trial_id=trial_control._R05_ID, case_id="CASE-002", conditions={},
               base="af8911205f8677355136b540be388083b3cc4f45",
               launcher_sha256="1984dc1e4c5725b1927259b76bd5f1cf7056fc19cedf7cbd8e7be09dafa27140",
               previous_sha256=previous, schema_sha256=trial_control._SCHEMA_SHA256, generator_limit=1,
               reviewer_limit=3, total_limit=4, max_additional_nano_usd=33504000, provider="openai", model="gpt-6-luna")
    approval = trial_control._canonical(r05)
    pin = sha256(approval).hexdigest()
    registration = trial_control._canonical(dict(r05, approval_sha256=pin, status="REGISTERED_UNUSED"))
    consumed = trial_control._canonical(dict(trial_id=r05["trial_id"], status="CONSUMED",
                                             approval_sha256=pin, previous_sha256=previous,
                                             registration_sha256=sha256(registration).hexdigest()))
    start = dict(event="continuation", phase="P2", case=None, model="gpt-6-luna", calls=9,
                 remaining_nano_usd=487096500, trial_id=r05["trial_id"], case_id="CASE-002",
                 previous_sha256=previous, approval_sha256=pin, base=r05["base"], prior_generator=7,
                 prior_reviewer=2, prior_reserved_nano_usd=112903500, adopted=0, generator_limit=1, reviewer_limit=3)
    stop = dict(event="stop", phase="P2", case=1, model="gpt-6-luna", calls=10,
                remaining_nano_usd=472288500, reason="diagnostic_rejected")
    log = b"\n".join(map(trial_control._canonical, (start, stop))) + b"\n"
    (directory / "VM-6l-P2-next.jsonl").write_bytes(log)
    (authority / "VM-6l-P2-next.approval.json").write_bytes(approval)
    (ledger / f"{r05['trial_id']}.registration.json").write_bytes(registration)
    (ledger / f"{previous}.next.consumed.json").write_bytes(consumed)
    (authority / "VM-6l-P2-next.consumed").write_bytes(consumed)
    pins = {key: sha256(data).hexdigest() for key, data in
            dict(log=log, approval=approval, registration=registration, consumed=consumed).items()}
    test.enterContext(patch.object(trial_control, "_R05_SHA256", pins))
    previous = pins["log"]
    r08 = dict(format="VM-P2-after-r05-v1", trial_id=trial_control._R08_ID, case_id="CASE-002", conditions={},
               base="a4d3ed7870b0707a7503c7bda8658a7a069cca1c",
               launcher_sha256="5b558d1d9db33a71192028885dce64b5437305e2d97fbbd886fed5e1af2b2ed8",
               previous_sha256=previous, schema_sha256=trial_control._SCHEMA_SHA256, generator_limit=1,
               reviewer_limit=3, total_limit=4, max_additional_nano_usd=33504000, provider="openai", model="gpt-6-luna")
    approval = trial_control._canonical(r08)
    pin = sha256(approval).hexdigest()
    registration = trial_control._canonical(dict(r08, approval_sha256=pin, status="REGISTERED_UNUSED"))
    consumed = trial_control._canonical(dict(trial_id=r08["trial_id"], status="CONSUMED",
                                             approval_sha256=pin, previous_sha256=previous,
                                             registration_sha256=sha256(registration).hexdigest()))
    start = dict(event="continuation", phase="P2", case=None, model="gpt-6-luna", calls=10,
                 remaining_nano_usd=472288500, trial_id=r08["trial_id"], case_id="CASE-002",
                 previous_sha256=previous, approval_sha256=pin, base=r08["base"], prior_generator=8,
                 prior_reviewer=2, prior_reserved_nano_usd=127711500, adopted=0, generator_limit=1, reviewer_limit=3)
    stop = dict(event="stop", phase="P2", case=1, model="gpt-6-luna", calls=11,
                remaining_nano_usd=457398375, reason="diagnostic_rejected")
    log = b"\n".join(map(trial_control._canonical, (start, stop))) + b"\n"
    (directory / "VM-6l-P2-after-r05.jsonl").write_bytes(log)
    (authority / "VM-6l-P2-after-r05.approval.json").write_bytes(approval)
    (ledger / f"{r08['trial_id']}.registration.json").write_bytes(registration)
    (ledger / f"{previous}.next.consumed.json").write_bytes(consumed)
    (authority / "VM-6l-P2-after-r05.consumed").write_bytes(consumed)
    pins = {key: sha256(data).hexdigest() for key, data in
            dict(log=log, approval=approval, registration=registration, consumed=consumed).items()}
    test.enterContext(patch.object(trial_control, "_R08_SHA256", pins))
    scope = dict(format="VM-P2-batch-v1", trial_ids=["fake-next", "fake-second", "fake-third"],
                 expires_at="2099-01-01T00:00:00Z", case_id="CASE-002", conditions={},
                 base="a" * 40, launcher_sha256="b" * 64, previous_sha256=pins["log"],
                 schema_sha256=trial_control._SCHEMA_SHA256, generator_limit=1, reviewer_limit=3,
                 total_limit=12, max_additional_nano_usd=100512000, per_trial_nano_usd=33504000,
                 input_limit=8000, generator_output_limit=8192, reviewer_output_limit=2048,
                 provider="openai", model="gpt-6-luna", assets=trial_control._asset_pins())
    data = trial_control._canonical(scope)
    pin = sha256(data).hexdigest()
    (authority / "VM-6l-P2-batch.approval.json").write_bytes(data)
    (ledger / "VM-6l-P2-batch.registration.json").write_bytes(
        trial_control._canonical(dict(scope, approval_sha256=pin, status="REGISTERED_UNUSED")))
    grant = P2Continuation("fake-next", "CASE-002", 1, 3, previous_sha256=pins["log"],
                           approval_sha256=pin, launcher_sha256="b" * 64, base="a" * 40)
    if consume:
        trial_control.consume_p2_approval(grant, operator="offline")
    env = dict(VOICEMYSTERY_TRIAL_PHASE="P2", VOICEMYSTERY_TRIAL_DIR=str(directory),
               VOICEMYSTERY_PROVIDER="openai", VOICEMYSTERY_MODEL="gpt-6-luna", VOICEMYSTERY_ALLOW_REAL_API="1")
    return directory, env, grant


def _open_next(test, folder):
    directory, env, grant = _next_scope(test, folder)
    control = TrialControl.from_environment(env, _config(), continuation=grant)
    test.addCleanup(control.close)
    return directory, control


class _LegacyFakeTrial(TrialControl):
    """Retain historical isolated limit and retry tests without a production P2 grant."""

    def _start_p2(self):
        self._record("start")


class TrialLimitsTests(unittest.TestCase):
    def setUp(self):
        self.log = StringIO()
        self.ask = Mock(return_value=_response())
        self.config = _config()
        self.cancelled = Event()

    def begin(self, phase="P2", case_id=None):
        self.trial = _LegacyFakeTrial(phase, self.log)
        self.assertTrue(self.trial.begin_case(case_id, self.cancelled))

    def send(self, role=GEN, prompt="fixture-private-prompt"):
        return self.trial.call(LLMRequest("test", role, prompt), self.config, self.ask)

    def test_explicit_phase_and_exclusive_log(self):
        self.assertIsNone(TrialControl.from_environment({}, self.config))
        with TemporaryDirectory() as folder:
            env = dict(VOICEMYSTERY_TRIAL_PHASE="P2", VOICEMYSTERY_TRIAL_DIR=folder,
                       VOICEMYSTERY_PROVIDER="openai", VOICEMYSTERY_MODEL="gpt-6-luna",
                       VOICEMYSTERY_ALLOW_REAL_API="1")
            for key, value in (("VOICEMYSTERY_TRIAL_PHASE", "P4"), ("VOICEMYSTERY_MODEL", ""),
                               ("VOICEMYSTERY_ALLOW_REAL_API", "0"), ("VOICEMYSTERY_PROVIDER", "xai")):
                with self.subTest(key=key), self.assertRaises(ValueError):
                    TrialControl.from_environment(env | {key: value}, self.config)
            with self.assertRaises(ValueError):
                TrialControl.from_environment(env, self.config)
            self.assertFalse(list(Path(folder).iterdir()))
            old = P2Continuation("fake-review", "CASE-002", 1, 3)
            with patch("bridge.trial_control._p2_directory", return_value=Path(folder)):
                with self.assertRaises(ValueError):
                    TrialControl.from_environment(env, self.config, continuation=old)
            self.assertFalse(list(Path(folder).iterdir()))
        directory, env, grant = _next_scope(self, Path(self.enterContext(TemporaryDirectory())))
        control = TrialControl.from_environment(env, self.config, continuation=grant)
        self.assertEqual((control.calls, control.remaining), (11, 457_398_375))
        with self.assertRaises(ValueError):
            TrialControl.from_environment(env, self.config, continuation=grant)
        control.close()
        with self.assertRaises(ValueError):
            TrialControl.from_environment(env, self.config, continuation=grant)
        self.assertEqual({f.name for f in directory.iterdir()}, {"VM-6l-P2.jsonl", "VM-6l-P2-next.jsonl", "VM-6l-P2-after-r05.jsonl",
                          "VM-6l-P2-batch-1.jsonl"})

    def test_p2_continuation_is_bound_to_the_approved_ledger_and_case(self):
        with self.assertRaises(ValueError):
            TrialControl("P2", self.log)
        directory, env, grant = _next_scope(self, Path(self.enterContext(TemporaryDirectory())))
        with patch("bridge.trial_control._p2_directory", return_value=directory):
            with self.assertRaises(ValueError):
                TrialControl.from_environment(env | {"VOICEMYSTERY_TRIAL_DIR": str(directory.parent)},
                                              self.config, continuation=grant)
            control = TrialControl.from_environment(env, self.config, continuation=grant)
            self.addCleanup(control.close)
            self.assertTrue(control.begin_case(None, self.cancelled))
            request = LLMRequest("test", GEN, "fixture", case_id="CASE-002")
            self.assertIsNotNone(control.call(request, self.config, self.ask))
            for _ in range(3):
                self.assertIsNotNone(control.call(LLMRequest("review", REVIEW, "fixture", case_id="CASE-002"), self.config, self.ask))
            self.assertIsNone(control.call(request, self.config, self.ask))
            self.assertEqual((control.calls, self.ask.call_count), (15, 4))
            rows = [json.loads(line) for line in (directory / "VM-6l-P2-batch-1.jsonl").read_text().splitlines()]
            self.assertEqual((rows[0]["prior_generator"], rows[0]["prior_reviewer"]), (9, 2))
            self.assertEqual(rows[0]["prior_reserved_nano_usd"], 142_601_625)
            self.assertEqual(rows[-1]["reason"], "call_limit")

    def test_continuation_rejects_missing_or_wrong_id_at_each_stage(self):
        from tests.unit.test_generated_scenario_validation import _fixture
        from tests.unit.test_scenario_generation_pipeline import _reviews

        fake = FakeLLM({GEN: [_success(_fixture().decode())], REVIEW: _reviews()})
        from game.scenario_generation import ScenarioGenerationRequest
        from game.scenario_generation_pipeline import run_scenario_generation
        run_scenario_generation(ScenarioGenerationRequest("test", "CASE-002"), lambda: nullcontext(fake))
        self.assertEqual([request.case_id for request in fake.calls], ["CASE-002"] * 4)
        for index, original in enumerate(fake.calls):
            for case in (None, "CASE-003"):
                with self.subTest(stage=index, case=case), TemporaryDirectory() as folder:
                    directory, env, grant = _next_scope(self, Path(folder))
                    control = TrialControl.from_environment(env, self.config, continuation=grant)
                    try:
                        self.assertTrue(control.begin_case(None, Event()))
                        ask = Mock(return_value=_response())
                        for request in fake.calls[:index]:
                            self.assertIsNotNone(control.call(request, self.config, ask))
                        before = (control.calls, control.remaining)
                        invalid = LLMRequest(original.request_id, original.role, original.prompt, case_id=case)
                        self.assertIsNone(control.call(invalid, self.config, ask))
                        self.assertTrue(control.stopped)
                        self.assertIsNone(control.call(original, self.config, ask))
                        self.assertEqual((control.calls, control.remaining), before)
                        self.assertEqual(ask.call_count, index)
                        rows = [json.loads(line) for line in (directory / "VM-6l-P2-batch-1.jsonl").read_text().splitlines()]
                        self.assertEqual(rows[-1]["reason"], "case_mismatch")
                        self.assertEqual(sum(row["event"] == "reserved" for row in rows), index)
                    finally:
                        control.close()

    def test_continuation_record_failure_and_wrong_case_stop_before_send(self):
        for failure in ("fsync", "case"):
            directory, env, grant = _next_scope(self, Path(self.enterContext(TemporaryDirectory())))
            with patch("bridge.trial_control._p2_directory", return_value=directory):
                control = TrialControl.from_environment(env, self.config, continuation=grant)
                self.addCleanup(control.close)
                self.assertTrue(control.begin_case(None, Event()))
                if failure == "fsync":
                    request = LLMRequest("test", GEN, "fixture", case_id="CASE-002")
                    with patch("bridge.trial_control.os.fsync", side_effect=OSError), self.assertRaises(OSError):
                        control.call(request, self.config, self.ask)
                else:
                    request = LLMRequest("test", GEN, "fixture", case_id="CASE-003")
                    self.assertIsNone(control.call(request, self.config, self.ask))
                self.assertTrue(control.stopped)
                self.assertIsNone(control.call(request, self.config, self.ask))
                self.ask.assert_not_called()
                with self.assertRaises(ValueError):
                    TrialControl.from_environment(env, self.config, continuation=grant)

    def test_next_consumption_and_evidence_fail_closed(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        directory, env, grant = _next_scope(self, folder, consume=False)
        with self.assertRaises(ValueError):
            TrialControl.from_environment(env, self.config, continuation=grant)
        with self.assertRaises(ValueError):
            trial_control.consume_p2_approval(replace(grant, previous_sha256="0" * 64), operator="offline")
        with self.assertRaises(ValueError):
            trial_control.consume_p2_approval(replace(grant, trial_id=trial_control._R02_ID), operator="offline")
        prior = directory / "VM-6l-P2.jsonl"
        original = prior.read_bytes()
        prior.unlink()
        with self.assertRaises(OSError):
            trial_control.consume_p2_approval(grant, operator="offline")
        prior.write_bytes(original + b"\n")
        with self.assertRaises(ValueError):
            trial_control.consume_p2_approval(grant, operator="offline")
        prior.write_bytes(original)
        trial_control.consume_p2_approval(grant, operator="offline")
        with self.assertRaises(ValueError):
            trial_control.consume_p2_approval(grant, operator="offline")
        control = TrialControl.from_environment(env, self.config, continuation=grant)
        control.close()
        self.assertEqual(prior.read_bytes(), original)
        self.assertEqual(control.calls, 11)
        with self.assertRaises(ValueError):
            TrialControl.from_environment(env, self.config, continuation=grant)

    def test_r05_chain_and_new_scope_fail_closed(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        directory, env, grant = _next_scope(self, folder, consume=False)
        ledger = folder / "external"
        authority = folder / "trial-authority"
        log = directory / "VM-6l-P2-next.jsonl"
        for path in (log, authority / "VM-6l-P2-next.approval.json", authority / "VM-6l-P2-next.consumed",
                     ledger / f"{trial_control._R05_ID}.registration.json",
                     ledger / f"{trial_control._R02_SHA256['log']}.next.consumed.json"):
            original = path.read_bytes()
            path.unlink()
            with self.assertRaises(OSError):
                trial_control.consume_p2_approval(grant, operator="offline")
            path.write_bytes(original + b" ")
            with self.assertRaises(ValueError):
                trial_control.consume_p2_approval(grant, operator="offline")
            path.write_bytes(original)
        original = log.read_bytes()
        trial_control._verify_r05(directory, authority, ledger)
        for index, change in ((0, {"previous_sha256": "0" * 64}), (0, {"prior_generator": 8}),
                              (0, {"adopted": 1}), (-1, {"reason": "diagnostic_completed"}),
                              (-1, {"calls": 9}), (-1, {"remaining_nano_usd": 0})):
            with self.subTest(row=index, change=change):
                rows = list(map(json.loads, original.splitlines()))
                rows[index].update(change)
                log.write_bytes(b"\n".join(map(trial_control._canonical, rows)))
                # Match the modified bytes and bypass the grant check to exercise the row checks.
                with patch.dict(trial_control._R05_SHA256, log=sha256(log.read_bytes()).hexdigest()):
                    with self.assertRaisesRegex(ValueError, "^P2 R05 predecessor mismatch$"):
                        trial_control._verify_r05(directory, authority, ledger)
        log.write_bytes(original)
        for changed in (replace(grant, trial_id=trial_control._R05_ID.lower()),
                        replace(grant, previous_sha256=trial_control._R02_SHA256["log"]),
                        replace(grant, base="f" * 40), replace(grant, launcher_sha256="f" * 64),
                        replace(grant, approval_sha256=trial_control._R05_SHA256["approval"])):
            with self.assertRaises(ValueError):
                trial_control.consume_p2_approval(changed, operator="offline")
        approval = authority / "VM-6l-P2-batch.approval.json"
        original = approval.read_bytes()
        for change in ({"format": "VM-P2-next-v1"}, {"extra": True}, {"conditions": {"actor": "x"}}):
            data = trial_control._canonical(json.loads(original) | change)
            approval.write_bytes(data)
            with self.assertRaises(ValueError):
                trial_control.consume_p2_approval(replace(grant, approval_sha256=sha256(data).hexdigest()),
                                                  operator="offline")
        approval.write_bytes(original)
        (ledger / "other.registration.json").write_bytes(b"{}")
        with self.assertRaises(ValueError):
            trial_control.consume_p2_approval(grant, operator="offline")
        self.assertFalse((directory / trial_control._log_name(1)).exists())
        self.assertFalse(grant._consumed)

    def test_batch_scope_and_deadline(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        directory, env, grant = _next_scope(self, folder, consume=False)
        approval = folder / "trial-authority/VM-6l-P2-batch.approval.json"
        registration = folder / "external/VM-6l-P2-batch.registration.json"
        original = json.loads(approval.read_bytes())
        for change in ({"expires_at": "2000-01-01T00:00:00Z"}, {"expires_at": "2099-01-01"},
                       {"trial_ids": ["fake-next", "FAKE-NEXT"]}, {"trial_ids": ["fake-next", trial_control._R08_ID]},
                       {"trial_ids": ["fake-next", "b", "c", "d"]}, {"total_limit": 13},
                       {"max_additional_nano_usd": 100512001}, {"per_trial_nano_usd": 33504001},
                       {"model": "other"}, {"provider": "other"}, {"input_limit": 8001},
                       {"generator_output_limit": 8193}, {"reviewer_output_limit": 2049},
                       {"assets": {}}, {"previous_sha256": "0" * 64}):
            with self.subTest(change=change):
                scope = original | change
                data = trial_control._canonical(scope)
                pin = sha256(data).hexdigest()
                approval.write_bytes(data)
                registration.write_bytes(trial_control._canonical(
                    dict(scope, approval_sha256=pin, status="REGISTERED_UNUSED")))
                with self.assertRaises(ValueError):
                    trial_control.consume_p2_approval(replace(grant, approval_sha256=pin), operator="offline")
        self.assertFalse((directory / trial_control._log_name(1)).exists())
        self.assertFalse(grant._consumed)
        with self.assertRaises(ValueError):
            replace(grant, number=4, confirmed_previous=True)
        with self.assertRaises(ValueError):
            replace(grant, number=2, trial_id="fake-second")

    def test_batch_r08_evidence_and_asset_changes(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        directory, env, grant = _next_scope(self, folder, consume=False)
        for path in (directory / "VM-6l-P2-after-r05.jsonl",
                     folder / "trial-authority/VM-6l-P2-after-r05.approval.json",
                     folder / "trial-authority/VM-6l-P2-after-r05.consumed",
                     folder / "external" / f"{trial_control._R08_ID}.registration.json",
                     folder / "external" / f"{trial_control._R05_SHA256['log']}.next.consumed.json"):
            original = path.read_bytes()
            path.write_bytes(original + b" ")
            with self.assertRaises(ValueError):
                trial_control.consume_p2_approval(grant, operator="offline")
            path.write_bytes(original)
        trial_control.consume_p2_approval(grant, operator="offline")
        control = TrialControl.from_environment(env, self.config, continuation=grant)
        self.addCleanup(control.close)
        control.begin_case(None, Event())
        with patch.object(trial_control, "_asset_pins", return_value={}):
            self.assertIsNone(control.call(LLMRequest("g", GEN, "test", case_id="CASE-002"), self.config, self.ask))
        self.ask.assert_not_called()
        self.assertTrue(control.stopped)

    def test_batch_stops_before_send_on_changed_receipt_or_expiry(self):
        for fault in ("receipt", "deadline", "batch_budget", "batch_calls"):
            with self.subTest(fault=fault):
                folder = Path(self.enterContext(TemporaryDirectory()))
                directory, control = _open_next(self, folder)
                control.begin_case(None, Event())
                request = LLMRequest("g", GEN, "test", case_id="CASE-002")
                if fault == "receipt":
                    (folder / "trial-authority/VM-6l-P2-batch-1.consumed").write_bytes(b"{}")
                elif fault == "deadline":
                    with patch.object(trial_control, "_check_deadline", side_effect=ValueError):
                        self.assertIsNone(control.call(request, self.config, self.ask))
                    self.assertTrue(control.stopped)
                elif fault == "batch_budget":
                    control.remaining = 457398375 - 100512000
                    control._opening = replace(control._opening, remaining=control.remaining)
                else:
                    control.calls = 23
                    control._opening = replace(control._opening, calls=control.calls)
                self.assertIsNone(control.call(request, self.config, self.ask))
                self.ask.assert_not_called()
                self.assertTrue(control.stopped)
                self.assertFalse((folder / "external/VM-6l-P2-batch-1.rejected.json").exists())

    def test_batch_rejects_partial_or_modified_previous_result(self):
        for fault in ("missing", "changed", "receipt", "seal", "cancelled"):
            with self.subTest(fault=fault):
                folder = Path(self.enterContext(TemporaryDirectory()))
                directory, env, grant = _next_scope(self, folder)
                control = TrialControl.from_environment(env, self.config, continuation=grant)
                control.begin_case(None, Event())
                control.call(LLMRequest("g", GEN, "test", case_id="CASE-002"), self.config, self.ask)
                control.validation(trial=1, stage="generation", result="fail", category=None,
                                   code="response_too_large", reviewer=None, action="stop")
                control.close()
                log = directory / trial_control._log_name(1)
                if fault == "cancelled":
                    log.write_bytes(log.read_bytes().replace(b"diagnostic_rejected", b"cancelled"))
                    with self.assertRaises(ValueError):
                        trial_control.seal_p2_rejection(grant)
                elif fault != "missing":
                    trial_control.seal_p2_rejection(grant)
                if fault == "changed":
                    log.write_bytes(log.read_bytes() + b"\n")
                if fault == "receipt":
                    (folder / "trial-authority/VM-6l-P2-batch-1.consumed").unlink()
                if fault == "seal":
                    (folder / "external/VM-6l-P2-batch-1.rejected.json").write_bytes(b"{}")
                second = replace(grant, trial_id="fake-second", number=2, confirmed_previous=True,
                                 previous_sha256=sha256(log.read_bytes()).hexdigest())
                with self.assertRaises((ValueError, OSError)):
                    trial_control.consume_p2_approval(second, operator="offline")
                self.assertFalse((directory / trial_control._log_name(2)).exists())

    def test_batch_maximum_reservations_across_three_trials(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        directory, env, grant = _next_scope(self, folder, consume=False)
        limit = 2 * (8000 - generator_input("", generation_output()))
        generator = LLMRequest("g", GEN, "a" * limit, case_id="CASE-002")
        reviewer = LLMRequest("r", REVIEW, "a" * 13952, case_id="CASE-002")
        for number in range(1, 4):
            trial_control.consume_p2_approval(grant, operator="offline")
            control = TrialControl.from_environment(env, self.config, continuation=grant)
            control.begin_case(None, Event())
            for request in (generator, reviewer, reviewer, reviewer):
                self.assertIsNotNone(control.call(request, self.config, self.ask))
            for stage in ("generation", "structure", "references_assets_constraints", "reachability",
                          "semantic", "fairness"):
                control.validation(trial=1, stage=stage, result="pass", category=None, code=None,
                                   reviewer="accepted" if stage in ("semantic", "fairness") else None, action=None)
            control.validation(trial=1, stage="disclosure", result="fail", category="disclosure",
                               code="scenario_disclosure_violation", reviewer="rejected", action="stop")
            control.close()
            previous = trial_control.seal_p2_rejection(grant)
            if number < 3:
                grant = replace(grant, number=number + 1, trial_id=("fake-second", "fake-third")[number - 1],
                                previous_sha256=previous, confirmed_previous=True)
        self.assertEqual((control.calls, control.remaining, self.ask.call_count), (23, 356886375, 12))
        start = json.loads((directory / trial_control._log_name(3)).read_bytes().splitlines()[0])
        self.assertEqual((start["prior_generator"], start["prior_reviewer"], start["prior_reserved_nano_usd"]),
                         (11, 8, 209609625))

    def test_next_approval_write_failures_latch(self):
        for fault in ("write", "sync", "readback"):
            with self.subTest(fault=fault):
                folder = Path(self.enterContext(TemporaryDirectory()))
                directory, env, grant = _next_scope(self, folder, consume=False)
                branch = folder / "external" / f"{grant.previous_sha256}.next.consumed.json"
                if fault == "write":
                    original = Path.open

                    def short_write(path, *args, **kwargs):
                        stream = original(path, *args, **kwargs)
                        if path == branch:
                            write = stream.write
                            stream.write = lambda data: write(data[:1])
                        return stream

                    failure = patch.object(Path, "open", short_write)
                elif fault == "sync":
                    failure = patch.object(os, "fsync", side_effect=OSError)
                else:
                    original_read = Path.read_bytes
                    failure = patch.object(Path, "read_bytes",
                                           lambda path: b"" if path == branch else original_read(path))
                with failure, self.assertRaises(OSError):
                    trial_control.consume_p2_approval(grant, operator="offline")
                self.assertTrue(branch.exists())
                with self.assertRaises(ValueError):
                    trial_control.consume_p2_approval(grant, operator="offline")
                with self.assertRaises(ValueError):
                    TrialControl.from_environment(env, self.config, continuation=grant)
                self.assertFalse((directory / trial_control._log_name(1)).exists())

    def test_next_concurrent_processes(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        directory, env, grant = _next_scope(self, folder, consume=False)
        # Both processes use the same synthetic predecessor and the same fixed branch slot.
        child = """
import sys, json, os
from pathlib import Path
sys.path.insert(0, str(Path.cwd()))
from bridge import trial_control as tc
from types import SimpleNamespace
folder = Path(sys.argv[1])
tc._p2_directory = lambda: folder / "trial-control"
tc._ledger_directory = lambda: folder / "external"
tc._R02_SHA256, tc._R05_SHA256, tc._R08_SHA256 = json.loads(sys.argv[2])
grant = tc.P2Continuation(**json.loads(sys.argv[3]))
try:
    tc.consume_p2_approval(grant, operator="offline")
    cfg = SimpleNamespace(allow_real_api=True, framework_provider='openai', model=tc.MODEL,
                          explicit_generator_model=True)
    tc.TrialControl.from_environment(os.environ, cfg, continuation=grant).close()
except (FileExistsError, ValueError):
    sys.exit(3)
"""
        params = {f.name: getattr(grant, f.name) for f in fields(grant) if f.init}
        isolated = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR") if key in os.environ}
        command = [sys.executable, "-I", "-B", "-c", child, str(folder),
                   json.dumps([trial_control._R02_SHA256, trial_control._R05_SHA256, trial_control._R08_SHA256]), json.dumps(params)]
        workers = [subprocess.Popen(command, env=isolated | env, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.PIPE) for _ in range(2)]
        for worker in workers:
            worker.communicate(timeout=15)
        self.assertEqual(sorted(worker.returncode for worker in workers), [0, 3])
        self.assertTrue((directory / trial_control._log_name(1)).exists())
        self.assertTrue((folder / "trial-authority" / "VM-6l-P2-batch-1.consumed").exists())

    def test_next_maximum_reservation_and_last_response(self):
        directory, control = _open_next(self, Path(self.enterContext(TemporaryDirectory())))
        control.begin_case(None, Event())
        limit = 2 * (8000 - generator_input("", generation_output()))
        generator = LLMRequest("g", GEN, "a" * limit, case_id="CASE-002")
        reviewer = LLMRequest("r", REVIEW, "a" * 13952, case_id="CASE-002")
        for request in (generator, reviewer, reviewer, reviewer):
            self.assertIsNotNone(control.call(request, self.config, self.ask))
        self.assertEqual((control.calls, control.remaining), (15, 423_894_375))
        self.assertFalse(control.stopped)
        self.assertIsNone(control.call(reviewer, self.config, self.ask))
        self.assertEqual(self.ask.call_count, 4)

    def test_next_limits(self):
        for boundary in ("total", "budget", "reviewer", "input"):
            with self.subTest(boundary=boundary):
                directory, control = _open_next(self, Path(self.enterContext(TemporaryDirectory())))
                control.begin_case(None, Event())
                ask = Mock(return_value=_response())
                generator = LLMRequest("g", GEN, "fixture", case_id="CASE-002")
                reviewer = LLMRequest("r", REVIEW, "a" * 13952, case_id="CASE-002")
                if boundary == "total":
                    control.calls = 32
                    self.assertIsNone(control.call(generator, self.config, ask))
                    ask.assert_not_called()
                    continue
                self.assertIsNotNone(control.call(generator, self.config, ask))
                if boundary == "budget":
                    control.remaining = 457398375 - 33504000 + 6072000 - 1
                elif boundary == "reviewer":
                    for _ in range(3):
                        self.assertIsNotNone(control.call(reviewer, self.config, ask))
                else:
                    reviewer = replace(reviewer, prompt=reviewer.prompt + "a")
                before = (control.calls, control.remaining, ask.call_count)
                self.assertIsNone(control.call(reviewer, self.config, ask))
                self.assertEqual((control.calls, control.remaining, ask.call_count), before)
                self.assertTrue(control.stopped)

    def test_usage_classification(self):
        for value, status in ((42, "present"), (0, "present"), (None, "null"),
                              (-1, "invalid"), (True, "invalid"), ("1", "invalid"), (1.0, "invalid")):
            with self.subTest(value=value):
                self.log = StringIO()
                self.begin()
                self.ask.return_value = _response(usage=SimpleNamespace(input_tokens=value, output_tokens=0))
                self.send()
                row = next(r for r in map(json.loads, self.log.getvalue().splitlines()) if r["event"] == "finished")
                self.assertEqual((row["input_usage_status"], row["output_usage_status"]), (status, "present"))
                self.assertEqual(row["input_tokens"], value if status == "present" else None)
                self.assertEqual(row["output_tokens"], 0)
                self.assertEqual(self.trial.remaining, 600000000 - row["reserved_nano_usd"])
        for response, status in ((None, "result_unavailable"), (_response(), "usage_absent"),
                                 (_response(usage=SimpleNamespace(total_tokens=5)), "field_missing")):
            self.log = StringIO()
            self.cancelled = Event()
            self.begin()
            self.ask.return_value = response
            self.send()
            row = next(r for r in map(json.loads, self.log.getvalue().splitlines()) if r["event"] == "finished")
            self.assertEqual((row["input_usage_status"], row["output_usage_status"]), (status, status))
            self.assertIsNone(row["input_tokens"])
            self.assertIsNone(row["output_tokens"])

    def test_reference_log_boundary(self):
        self.begin()
        fields = dict(trial=1, stage="references_assets_constraints", result="fail",
                      category="references_assets_constraints", code="invalid_reference", reviewer=None, action="stop")
        for code in ("actor", "speaker", "contradiction_fact", "clue_fact", "clue_testimony",
                     "disclosure_target", "condition_clue", "condition_intent"):
            self.trial.validation(**fields, reference_diagnostic=code)
            self.assertEqual(json.loads(self.log.getvalue().splitlines()[-1])["reference_diagnostic"], code)
        for value in ("private", "actor ", True, 1, ["actor"], {"secret": "private"}, None):
            self.trial.validation(**fields, reference_diagnostic=value)
            self.assertNotIn("reference_diagnostic", json.loads(self.log.getvalue().splitlines()[-1]))
        for change in ({"stage": "semantic"}, {"result": "pass"}, {"result": "cancelled"},
                       {"category": "structure"}, {"code": "invalid_testimony"}, {"reviewer": "rejected"}):
            self.trial.validation(**(fields | change), reference_diagnostic="actor")
            self.assertNotIn("reference_diagnostic", json.loads(self.log.getvalue().splitlines()[-1]))
        self.assertNotIn("private", self.log.getvalue())

    def test_semantic_log_boundary(self):
        counts = dict.fromkeys(trial_control._CODES, 0)
        counts["fact_conflict"] = 1
        diagnostic = {"total": 1, "counts": counts}
        for change in ({"total": True}, {"total": 0}, {"total": 17}, {"total": 2},
                       {"counts": counts | {"fact_conflict": True}}, {"counts": counts | {"clue_conflict": -1}},
                       {"counts": counts | {"private": 0}}, {"counts": {}}, {"private": "body"}):
            self.log = StringIO()
            self.begin()
            self.trial.validation(trial=1, stage="semantic", result="fail", category="semantic_consistency",
                                  code="semantic_inconsistency", reviewer="rejected", action="stop",
                                  semantic_diagnostic=diagnostic | change)
            self.assertTrue(self.trial.stopped)
            self.assertNotIn("private", self.log.getvalue())
            self.assertNotIn("semantic_diagnostic\":", self.log.getvalue())
            self.assertIn("invalid_semantic_diagnostic", self.log.getvalue())
            self.assertIsNone(self.send())
            self.ask.assert_not_called()

    def test_p2_boundaries(self):
        self.begin()
        for case in range(2):
            if case:
                self.assertTrue(self.trial.begin_case(None, Event()))
            for _ in range(4):
                self.assertIsNotNone(self.send())
                for _ in range(3):
                    self.assertIsNotNone(self.send(REVIEW))
        self.assertEqual(self.ask.call_count, 32)
        self.assertEqual(self.trial.calls, 32)
        self.assertIsNone(self.send())
        self.assertFalse(self.trial.begin_case(None, Event()))
        self.assertEqual(self.ask.call_count, 32)

    def test_p2_per_case_limits(self):
        self.begin()
        for _ in range(4):
            self.send()
        self.assertIsNone(self.send())
        self.assertTrue(self.cancelled.is_set())
        self.assertEqual(self.ask.call_count, 4)

    def test_third_case_blocked_even_with_unused_calls(self):
        self.begin()
        self.assertTrue(self.trial.begin_case(None, Event()))
        self.assertFalse(self.trial.begin_case(None, Event()))
        self.assertIsNone(self.send())
        self.ask.assert_not_called()

    def test_p3_question_limit_without_model_calls(self):
        self.begin("P3", "CASE-002")
        for _ in range(10):
            self.assertTrue(self.trial.question())
        self.assertTrue(self.trial.begin_case("CASE-002", Event()))
        self.assertFalse(self.trial.question())
        self.assertIsNone(self.send(INTENT))
        self.ask.assert_not_called()

    def test_p3_limits_and_reload(self):
        self.begin("P3", "CASE-002")
        for i in range(2):
            case_id = f"CASE-{i+2:03d}"
            self.assertTrue(self.trial.begin_case(case_id, Event()))
            for _ in range(10):
                self.assertTrue(self.trial.question())
                self.assertIsNotNone(self.send(INTENT))
                self.assertIsNotNone(self.send(REPLY))
            self.assertIsNotNone(self.send(DEDUCTION))
        self.assertEqual(self.ask.call_count, 42)
        self.assertTrue(self.trial.begin_case("CASE-002", Event()))
        self.assertFalse(self.trial.question())
        self.assertIsNone(self.send(DEDUCTION))
        self.assertEqual(self.ask.call_count, 42)

    def test_p3_repeated_deduction_and_wrong_role(self):
        self.begin("P3", "CASE-002")
        self.assertIsNotNone(self.send(DEDUCTION))
        self.assertIsNone(self.send(DEDUCTION))
        self.assertEqual(self.ask.call_count, 1)
        self.begin("P3", "CASE-002")
        self.assertIsNone(self.send(GEN))
        self.assertEqual(self.ask.call_count, 1)

    def test_budget_and_input_fail_before_send(self):
        self.begin()
        self.trial.remaining = 3 * (8000 * 125 + 8192 * 500)
        limit = 2 * (8000 - generator_input("", generation_output()))
        self.assertEqual(generator_input("a" * limit, generation_output()), 8000)
        self.assertIsNotNone(self.send(prompt="a" * limit))
        self.assertEqual(self.trial.remaining, 0)
        self.assertIsNone(self.send(REVIEW))
        self.assertEqual(self.ask.call_count, 1)
        self.begin()
        with self.assertRaisesRegex(ValueError, "input_limit"):
            generator_input("a" * (limit + 1), generation_output())
        self.assertIsNone(self.send(prompt="a" * (limit + 1)))
        self.assertEqual(self.ask.call_count, 1)
        self.begin()
        self.trial.remaining = 3 * (8000 * 125 + 8192 * 500) - 1
        self.assertIsNone(self.send(prompt="a" * limit))
        self.assertEqual(self.ask.call_count, 1)
        self.assertEqual(self.trial.calls, 0)

    def test_missing_usage_retains_reservation_and_redacts(self):
        self.begin()
        self.assertIsNotNone(self.send())
        remaining = self.trial.remaining
        self.ask.return_value = _response(usage=SimpleNamespace(input_tokens=44, output_tokens=12))
        self.assertIsNotNone(self.send(REVIEW))
        rows = [json.loads(line) for line in self.log.getvalue().splitlines()]
        finished = [row for row in rows if row["event"] == "finished"]
        self.assertIsNone(finished[0]["input_tokens"])
        self.assertIsNone(finished[0]["output_tokens"])
        self.assertEqual(finished[0]["remaining_nano_usd"], remaining)
        self.assertEqual((finished[1]["input_tokens"], finished[1]["output_tokens"]), (44, 12))
        self.assertIsNone(finished[1]["http_attempts"])
        self.assertIsNone(finished[1]["billed_usd"])
        self.assertNotIn("fixture-", self.log.getvalue())

    def test_failed_calls_are_charged_and_stop(self):
        for result in [_response(finish="length"), _response(finish="unknown"), _response(""),
                       _response(finish="refused"), RuntimeError("fixture-secret")]:
            with self.subTest(kind=type(result)):
                self.cancelled = Event()
                self.begin()
                self.ask.reset_mock()
                self.ask.side_effect = [result]
                self.assertIsNone(self.send())
                self.assertTrue(self.cancelled.is_set())
                self.assertIsNone(self.send())
                self.assertEqual(self.ask.call_count, 1)
                self.assertEqual(self.trial.calls, 1)
                self.assertLess(self.trial.remaining, 600_000_000)
        self.assertNotIn("fixture-", self.log.getvalue())

    def test_failed_reservation_log_prevents_send(self):
        self.begin()
        with patch.object(self.log, "write", side_effect=OSError("fixture-secret")):
            with self.assertRaises(OSError):
                self.send()
        self.assertTrue(self.trial.stopped)
        self.assertTrue(self.cancelled.is_set())
        self.assertIsNone(self.send())
        self.ask.assert_not_called()

    def test_actual_usage_outside_limit_stops(self):
        for input_tokens, output_tokens in ((8001, 1), (8, 8193)):
            self.cancelled = Event()
            self.begin()
            self.ask.return_value = _response(usage=SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens))
            self.assertIsNone(self.send())
            self.assertTrue(self.cancelled.is_set())
            self.assertEqual(self.trial.calls, 1)

    def test_wrong_model_and_cancellation(self):
        self.begin()
        self.config = _config(model="gpt-4o-mini")
        self.assertIsNone(self.send())
        self.ask.assert_not_called()
        self.config = _config()
        self.cancelled = Event()
        self.begin()
        self.cancelled.set()
        self.assertIsNone(self.send())
        self.ask.assert_not_called()


class TrialIPCIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.events = Queue()
        self.store = ScenarioStore(Path(self.enterContext(TemporaryDirectory())) / "generated")
        self.log = StringIO()
        self.enterContext(patch.dict("os.environ", {"VOICEMYSTERY_ALLOW_REAL_API": "1"}))
        self.enterContext(patch("socket.socket", side_effect=AssertionError("Offline only")))

    def setup_controller(self, fake, phase="P2", *, trial=None):
        self.trial = trial if trial is not None else _LegacyFakeTrial(phase, self.log)
        provider = FrameworkTextProvider(config=_config(), trial=self.trial)

        def ask(request, *, max_output_tokens, **kwargs):
            self.assertEqual("structured_output" in kwargs, request.role is GEN)
            response = fake.generate(request)
            return _response(response.value, "stop" if response.status is ResultStatus.SUCCESS else "error")

        self.enterContext(patch.object(provider, "_ask", side_effect=ask))
        self.controller = session_ipc._Controller(
            TextConversation(provider), self.events, trial=self.trial, store=self.store,
            voice_config=_config(), open_provider=lambda: nullcontext(provider),
        )
        self.addCleanup(self.controller.worker.join, 3)
        self.addCleanup(self.controller.stop)

    def send(self, command, payload, request_id="start", state=None):
        envelope = dict(protocol_version=1, request_id=request_id, command=command, payload=payload,
                        session_id=state["session_id"] if state else None,
                        expected_state_version=state["state_version"] if state else None)
        return session_ipc._handle(self.controller, json.dumps(envelope).encode())[0]

    def terminal(self):
        event, value = self.events.get(timeout=3)
        self.assertEqual(event, "completion")
        return self.controller.complete(*value)

    def test_trial_startup_disables_audio_factories(self):
        with TemporaryDirectory() as directory:
            directory, env, grant = _next_scope(self, Path(directory))
            with (patch.dict("os.environ", env), patch.object(session_ipc, "load_config", return_value=_config()),
                  patch.object(session_ipc, "configured_stt") as stt,
                  patch.object(session_ipc, "configured_tts") as tts,
                  patch.object(session_ipc, "_read_requests", side_effect=lambda events: events.put(("eof", None)))):
                self.assertEqual(session_ipc.main(store=self.store), 1)
                with patch("bridge.trial_control._p2_directory", return_value=Path(directory)):
                    self.assertEqual(session_ipc.main(store=self.store, continuation=grant), 0)
                stt.assert_not_called()
                tts.assert_not_called()
                self.assertEqual(session_ipc.main(store=self.store), 1)

    def test_continuation_stops_at_first_rejection_without_saving(self):
        directory, control = _open_next(self, Path(self.enterContext(TemporaryDirectory())))
        fake = FakeLLM({GEN: [_success("{")]})
        self.setup_controller(fake, trial=control)
        self.assertIsNone(self.send("new_generated_game", {"conditions": {}}))
        self.assertEqual(self.terminal()["payload"]["code"], "cancelled")
        self.assertTrue(control.stopped)
        self.assertEqual((fake.call_count, control.calls), (1, 12))
        self.assertFalse(list(self.store._root.rglob("*.json")))
        rows = [json.loads(line) for line in (directory / "VM-6l-P2-batch-1.jsonl").read_text().splitlines()]
        self.assertEqual(rows[-1]["reason"], "diagnostic_rejected")
        self.assertEqual(rows[-2]["action"], "stop")
        self.assertEqual(self.send("new_generated_game", {"conditions": {}}, "next")["payload"]["code"], "cancelled")

    def test_reference_rejection_and_durable_failure_stop(self):
        from tests.unit.test_generated_scenario_validation import _fixture, _raw

        for fail_sync in (False, True):
            with self.subTest(fail_sync=fail_sync):
                directory, control = _open_next(self, Path(self.enterContext(TemporaryDirectory())))
                data = json.loads(_fixture())
                data["clues"][0]["fact_ids"] = ["FT-999"]
                fake = FakeLLM({GEN: [_success(_raw(data).decode())]})
                self.setup_controller(fake, trial=control)
                record = control._record

                def failing(event, **details):
                    if "reference_diagnostic" in details:
                        with patch.object(os, "fsync", side_effect=OSError):
                            return record(event, **details)
                    return record(event, **details)

                if fail_sync:
                    control._record = failing
                self.assertIsNone(self.send("new_generated_game", {"conditions": {}}))
                self.assertEqual(self.terminal()["payload"]["code"], "cancelled")
                self.assertTrue(control.stopped)
                self.assertEqual((fake.call_count, control.calls), (1, 12))
                self.assertFalse(list(self.store._root.rglob("*.json")))
                rows = [json.loads(line) for line in (directory / trial_control._log_name(1)).read_text().splitlines()]
                self.assertNotIn("FT-999", str(rows))
                if not fail_sync:
                    self.assertEqual(rows[-1]["reason"], "diagnostic_rejected")
                    self.assertEqual(rows[-2]["reference_diagnostic"], "clue_fact")
                    self.assertEqual([row["stage"] for row in rows if row["event"] == "validation"],
                                     ["generation", "references_assets_constraints"])

    def test_next_full_approval_and_rejection(self):
        from tests.unit.test_scenario_generation_pipeline import _fixture, _reviews, _response as verdict

        for accepted in (True, False):
            with self.subTest(accepted=accepted):
                self.store = ScenarioStore(Path(self.enterContext(TemporaryDirectory())) / "generated")
                directory, control = _open_next(self, Path(self.enterContext(TemporaryDirectory())))
                reviews = _reviews() if accepted else [verdict({"verdict": "inconsistent", "findings": [
                    {"code": "fact_conflict", "references": ["truth"]},
                    {"code": "fact_conflict", "references": ["world"]},
                    {"code": "timeline_conflict", "references": ["facts:FT-001"]},
                ]})]
                fake = FakeLLM({GEN: [_success(_fixture().decode())], REVIEW: reviews})
                self.setup_controller(fake, trial=control)
                self.assertIsNone(self.send("new_generated_game", {"conditions": {}}))
                terminal = self.terminal()
                self.assertTrue(control.stopped)
                self.assertEqual(fake.call_count, 4 if accepted else 2)
                self.assertEqual(control.calls, 15 if accepted else 13)
                rows = [json.loads(line) for line in (directory / trial_control._log_name(1)).read_text().splitlines()]
                if accepted:
                    self.assertEqual(terminal["status"], "ok")
                    self.assertEqual(self.store.load_adopted("CASE-002").raw_json, _fixture())
                    self.assertEqual(rows[-1]["reason"], "diagnostic_completed")
                else:
                    self.assertEqual(terminal["payload"]["code"], "cancelled")
                    self.assertEqual(rows[-1]["reason"], "diagnostic_rejected")
                    self.assertFalse(list(self.store._root.rglob("*.json")))
                    diagnostic = rows[-2]["semantic_diagnostic"]
                    self.assertEqual(diagnostic["total"], 3)
                    self.assertEqual(diagnostic["counts"]["fact_conflict"], 2)
                    self.assertEqual(diagnostic["counts"]["timeline_conflict"], 1)
                    self.assertNotIn("FT-001", str(rows))
                self.assertEqual(self.send("new_generated_game", {"conditions": {}}, "next")["payload"]["code"],
                                 "cancelled")

    def test_batch_stops_on_adoption_or_after_three_trials(self):
        from tests.unit.test_scenario_generation_pipeline import _fixture, _reviews, _leak, _response as verdict

        for adopt_at in (1, 2, None):
            with self.subTest(adopt_at=adopt_at):
                folder = Path(self.enterContext(TemporaryDirectory()))
                directory, env, grant = _next_scope(self, folder, consume=False)
                approval = folder / "trial-authority/VM-6l-P2-batch.approval.json"
                original = approval.read_bytes()
                for number in range(1, 4):
                    trial_control.consume_p2_approval(grant, operator="offline")
                    control = TrialControl.from_environment(env, _config(), continuation=grant)
                    self.store = ScenarioStore(folder / f"store-{number}")
                    reviews = _reviews()
                    if number != adopt_at:
                        reviews[-1] = verdict(_leak("initial"))
                    fake = FakeLLM({GEN: [_success(_fixture().decode())], REVIEW: reviews})
                    self.setup_controller(fake, trial=control)
                    self.assertIsNone(self.send("new_generated_game", {"conditions": {}}))
                    terminal = self.terminal()
                    self.assertTrue(control.stopped)
                    self.assertEqual(fake.call_count, 4)
                    self.assertEqual(control.calls, 11 + number * 4)
                    self.assertEqual(approval.read_bytes(), original)
                    control.close()
                    with self.assertRaises(ValueError):
                        trial_control.consume_p2_approval(grant, operator="offline")
                    if number == adopt_at:
                        self.assertEqual(terminal["status"], "ok")
                        self.assertEqual(self.store.load_adopted("CASE-002").raw_json, _fixture())
                        with self.assertRaises(ValueError):
                            trial_control.seal_p2_rejection(grant)
                        self.assertFalse((folder / "external" / f"VM-6l-P2-batch-{number}.rejected.json").exists())
                        next_trial = replace(grant, number=number + 1, trial_id=("fake-second", "fake-third")[number - 1],
                                             previous_sha256=sha256((directory / trial_control._log_name(number))
                                                                    .read_bytes()).hexdigest(),
                                             confirmed_previous=True)
                        with self.assertRaises(ValueError):
                            trial_control.consume_p2_approval(next_trial, operator="offline")
                        break
                    self.assertEqual(terminal["payload"]["code"], "cancelled")
                    self.assertFalse(list(self.store._root.rglob("*.json")))
                    previous = trial_control.seal_p2_rejection(grant)
                    if number < 3:
                        grant = replace(grant, number=number + 1, trial_id=("fake-second", "fake-third")[number - 1],
                                        previous_sha256=previous, confirmed_previous=True)
                        with self.assertRaises(ValueError):
                            trial_control.consume_p2_approval(replace(grant, previous_sha256="0" * 64),
                                                              operator="offline")
                if adopt_at is None:
                    self.assertEqual(control.calls, 23)
                    self.assertGreaterEqual(control.remaining, 356886375)
                    with self.assertRaises(ValueError):
                        replace(grant, number=4, trial_id="fake-fourth")

    def test_next_rejects_conditions_before_reservation(self):
        directory, control = _open_next(self, Path(self.enterContext(TemporaryDirectory())))
        fake = FakeLLM({})
        self.setup_controller(fake, trial=control)
        self.assertEqual(self.send("new_generated_game", {"conditions": {"actor": "fixture"}})["payload"]["code"],
                         "cancelled")
        self.assertTrue(control.stopped)
        self.assertEqual((fake.call_count, control.calls), (0, 11))

    def test_next_diagnostic_failure_blocks_retry_and_adoption(self):
        from tests.unit.test_scenario_generation_pipeline import _fixture, _response as verdict
        directory, control = _open_next(self, Path(self.enterContext(TemporaryDirectory())))
        fake = FakeLLM({GEN: [_success(_fixture().decode())], REVIEW: [verdict({
            "verdict": "inconsistent", "findings": [{"code": "fact_conflict", "references": ["truth"]}],
        })]})
        record = control._record

        def failing(event, **details):
            if "semantic_diagnostic" in details:
                with patch.object(os, "fsync", side_effect=OSError):
                    return record(event, **details)
            return record(event, **details)

        self.enterContext(patch.object(control, "_record", failing))
        self.setup_controller(fake, trial=control)
        self.assertIsNone(self.send("new_generated_game", {"conditions": {}}))
        self.assertEqual(self.terminal()["payload"]["code"], "cancelled")
        self.assertTrue(control.stopped)
        self.assertEqual(fake.call_count, 2)
        self.assertFalse(list(self.store._root.rglob("*.json")))

    def test_quality_retry_then_adoption(self):
        from tests.unit.test_generated_scenario_validation import _fixture
        from tests.unit.test_scenario_generation_pipeline import _reviews
        fake = FakeLLM({GEN: [_success("{"), _success(_fixture().decode())], REVIEW: _reviews()})
        self.setup_controller(fake)
        self.assertIsNone(self.send("new_generated_game", {"conditions": {}}))
        self.assertEqual(self.terminal()["payload"]["scenario_id"], "CASE-002")
        self.assertEqual(fake.call_count, 5)
        self.assertFalse(self.trial.stopped)
        rows = [json.loads(line) for line in self.log.getvalue().splitlines()]
        self.assertEqual([row["trial"] for row in rows if row["event"] == "finished"], [1, 2, 2, 2, 2])
        self.assertEqual(rows[-1]["case_id"], "CASE-002")
        checks = [row for row in rows if row["event"] == "validation"]
        self.assertEqual((checks[1]["trial"], checks[1]["stage"], checks[1]["code"], checks[1]["action"]),
                         (1, "structure", "invalid_json", "retry"))
        self.assertEqual(checks[1]["json_diagnostic"], {
            "kind": "expected_quoted_key", "line": 1, "column": 2, "position": 1,
            "characters": 1, "bytes": 1, "code_fence": False, "starts_object": True, "ends_object": False,
        })
        self.assertEqual([row["stage"] for row in checks if row["trial"] == 2],
                         ["generation", "structure", "references_assets_constraints", "reachability",
                          "semantic", "fairness", "disclosure"])
        self.assertEqual([row["reviewer"] for row in checks[-3:]], ["accepted"] * 3)
        self.assertNotIn("fixture-secret", self.log.getvalue())
        self.assertNotIn("truth", self.log.getvalue())
        self.assertNotIn("ask_key_record", self.log.getvalue())

    def test_invalid_json_log_excludes_raw_candidate(self):
        raw = '{"fixture-secret":\n NaN}'
        fake = FakeLLM({GEN: [_success(raw)] * 4})
        self.setup_controller(fake)
        self.assertIsNone(self.send("new_generated_game", {"conditions": {}}))
        self.assertEqual(self.terminal()["payload"]["code"], "cancelled")
        self.assertEqual(fake.call_count, 4)
        rows = [json.loads(line) for line in self.log.getvalue().splitlines()]
        failures = [row for row in rows if row.get("code") == "invalid_json"]
        self.assertEqual([row["trial"] for row in failures], [1, 2, 3, 4])
        self.assertTrue(all(row["json_diagnostic"]["kind"] == "non_finite" for row in failures))
        self.assertNotIn("fixture-secret", self.log.getvalue())
        self.assertNotIn("NaN", self.log.getvalue())

    def test_diagnostic_failure_stops_before_review(self):
        fake = _provider()
        self.setup_controller(fake)
        with patch.object(self.trial, "validation", side_effect=OSError("fixture-secret")):
            self.assertIsNone(self.send("new_generated_game", {"conditions": {}}))
            self.assertEqual(self.terminal()["payload"]["code"], "cancelled")
        self.assertEqual(fake.call_count, 1)
        self.assertTrue(self.trial.stopped)
        self.assertTrue(self.events.empty())
        self.assertNotIn("fixture-secret", self.log.getvalue())

    def test_provider_failure_stops_before_retry_or_fallback(self):
        from tests.fakes.scripted_response import ScriptedResponse
        fake = FakeLLM({GEN: [ScriptedResponse(ResultStatus.PROVIDER_ERROR)]})
        self.setup_controller(fake)
        self.assertIsNone(self.send("new_generated_game", {"conditions": {}}))
        self.assertEqual(self.terminal()["payload"]["code"], "cancelled")
        self.assertEqual(fake.call_count, 1)
        self.assertTrue(self.trial.stopped)
        self.assertEqual(self.send("new_generated_game", {"conditions": {}}, "next")["payload"]["code"], "cancelled")
        self.assertTrue(self.events.empty())

    def test_cancel_while_worker_is_active(self):
        gate = ResponseGate()
        self.addCleanup(gate.close)
        fake = _provider(gate=gate)
        self.setup_controller(fake)
        self.assertIsNone(self.send("new_generated_game", {"conditions": {}}))
        self.assertTrue(gate.wait_until_started())
        self.assertEqual(self.send("cancel_game_start", {"target_request_id": "start"}, "cancel")["status"], "ok")
        self.assertTrue(self.events.empty())
        gate.release()
        self.assertEqual(self.terminal()["payload"]["code"], "cancelled")
        self.assertEqual(fake.call_count, 1)
        self.assertTrue(self.trial.stopped)

    def test_reviewer_error_stops_before_next_reviewer(self):
        from tests.fakes.scripted_response import ScriptedResponse
        from tests.unit.test_generated_scenario_validation import _fixture
        fake = FakeLLM({GEN: [_success(_fixture().decode())], REVIEW: [ScriptedResponse(ResultStatus.TIMEOUT)]})
        self.setup_controller(fake)
        self.assertIsNone(self.send("new_generated_game", {"conditions": {}}))
        self.assertEqual(self.terminal()["payload"]["code"], "cancelled")
        self.assertEqual([call.role for call in fake.calls], [GEN, REVIEW])
        last = json.loads(self.log.getvalue().splitlines()[-1])
        self.assertEqual((last["stage"], last["reviewer"], last["action"]), ("semantic", "provider_error", "stop"))
        self.assertEqual(self.send("new_generated_game", {"conditions": {}}, "next")["payload"]["code"], "cancelled")

    def test_exhausted_quality_retries_do_not_start_fixed_case(self):
        fake = FakeLLM({GEN: [_success("{")] * 4})
        self.setup_controller(fake)
        self.assertIsNone(self.send("new_generated_game", {"conditions": {}}))
        self.assertEqual(self.terminal()["payload"]["code"], "cancelled")
        self.assertEqual(fake.call_count, 4)
        self.assertTrue(self.trial.stopped)
        rows = [json.loads(line) for line in self.log.getvalue().splitlines()]
        self.assertEqual(rows[-2]["action"], "exhausted")
        self.assertEqual(rows[-1]["reason"], "generation_exhausted")
        self.assertTrue(self.events.empty())

    def test_p3_cancellation_waits_for_terminal_result(self):
        from dataclasses import replace
        from tests.unit.test_text_conversation import _analysis
        saved = _provider()
        self.store.generate_and_adopt("saved", {}, lambda: nullcontext(saved))
        gate = ResponseGate()
        self.addCleanup(gate.close)
        fake = FakeLLM({INTENT: [replace(_analysis("ask_key_record"), gate=gate)]})
        self.setup_controller(fake, "P3")
        self.assertIsNone(self.send("load_generated_game", {"case_id": "CASE-002"}))
        session = self.terminal()["payload"]
        state = self.send("start_investigation", {}, "investigation", session)["payload"]
        self.assertIsNone(self.send("investigate", {"text": "鍵の記録は？"}, "question", state))
        self.assertTrue(gate.wait_until_started())
        receipt = self.send("cancel_generation", {"target_request_id": "question"}, "cancel", state)
        self.assertEqual(receipt["status"], "ok")
        self.assertIsNone(self.controller.cancelled_response)
        self.assertTrue(self.events.empty())
        gate.release()
        self.assertEqual(self.terminal()["payload"]["code"], "cancelled")
        self.assertEqual(self.controller.manager.get_state(state["session_id"]), state)
        self.assertEqual(self.send("investigate", {"text": "次の質問"}, "next", state)["payload"]["code"], "cancelled")
        self.assertEqual(fake.call_count, 1)

    def test_audio_and_wrong_phase_are_blocked(self):
        fake = _provider()
        self.setup_controller(fake, "P3")
        self.assertEqual(self.send("voice_status", {})["payload"]["stt"]["availability"], "execution_disabled")
        state = dict(session_id="session", state_version=1)
        for command, payload in (("transcribe", {"wav_base64": "AA=="}), ("synthesize", {"turn": 1})):
            self.assertEqual(self.send(command, payload, command, state)["payload"]["code"], "invalid_request")
        self.assertEqual(self.send("new_generated_game", {"conditions": {}})["payload"]["code"], "cancelled")
        self.assertEqual(fake.call_count, 0)
