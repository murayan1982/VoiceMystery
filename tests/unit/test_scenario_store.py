"""VM-6i checks with a private store and the existing scripted generation pipeline."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import FrozenInstanceError, replace
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event, local
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from bridge.provider_contract import LLMRole
from game import scenario_store
from game.scenario_generation import ScenarioGenerationError
from game.scenario_generation_pipeline import FallbackOutcome, run_scenario_generation
from game.scenario_store import AdoptedScenario, ScenarioStore
from tests.fakes.fake_llm import FakeLLM
from tests.fakes.scripted_response import ResponseGate
from tests.unit.test_generated_scenario_validation import _fixture, _raw, _request
from tests.unit.test_scenario_generation_pipeline import _reviews, _success


class ScenarioStoreTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())) / "generated"
        self.store = ScenarioStore(self.root)
        self.directory = self.root / "CASE-002"
        self.scenario = self.directory / "scenario.json"
        self.manifest = self.directory / "manifest.json"
        self.raw = b" \r\n" + _fixture()
        self.fake = self.provider(self.raw)

    def provider(self, raw, number="002"):
        return FakeLLM({
            LLMRole.SCENARIO_GENERATOR: [_success(raw.decode())],
            LLMRole.SCENARIO_REVIEWER: _reviews(number),
        })

    def adopt(self, **kwargs):
        return self.store.generate_and_adopt("parent_private", {"actor": "主人"}, self.fake_scope, **kwargs)

    @contextmanager
    def fake_scope(self):
        yield self.fake

    def invalid(self, case_id="CASE-002"):
        with self.assertRaisesRegex(ScenarioGenerationError, "^stored_scenario_invalid$"):
            self.store.load_adopted(case_id)

    def test_adoption_and_reload(self):
        with patch.object(scenario_store, "run_scenario_generation", wraps=run_scenario_generation) as pipeline:
            result = self.adopt()
        pipeline.assert_called_once()
        self.assertIsInstance(result, AdoptedScenario)
        self.assertEqual((result.case_id, result.parent_request_id), ("CASE-002", "parent_private"))
        self.assertEqual(result.trial_request_id, self.fake.calls[0].request_id)
        self.assertNotEqual(result.parent_request_id, result.trial_request_id)
        self.assertEqual(result.raw_json, self.raw)
        self.assertEqual(self.scenario.read_bytes(), self.raw)
        self.assertEqual(result.sha256, sha256(self.raw).hexdigest())
        self.assertEqual(json.loads(self.manifest.read_bytes()), {
            "version": 1, "case_id": "CASE-002", "source": "generated", "parent_request_id": "parent_private",
            "trial_request_id": result.trial_request_id, "conditions": {"actor": "主人"},
            "sha256": result.sha256, "size": len(self.raw),
        })
        self.assertEqual(ScenarioStore(self.root).load_adopted("CASE-002"), result)
        self.assertEqual(self.fake.call_count, 4)
        self.assertEqual(set(self.directory.iterdir()), {self.manifest, self.scenario})

    def test_no_public_adoption_of_reconstructed_outcomes(self):
        outcome = run_scenario_generation(_request(), self.fake_scope)
        forged = replace(outcome, candidate=replace(outcome.candidate, raw_json=_fixture("003")))
        self.assertEqual({name for name in dir(self.store) if not name.startswith("_")},
                         {"generate_and_adopt", "load_adopted"})
        for value in (forged, forged.candidate):
            with self.assertRaisesRegex(ScenarioGenerationError, "^invalid_request_id$"):
                self.store.generate_and_adopt(value, None, self.fake_scope)
        self.assertFalse(self.root.exists())
        self.assertEqual(self.fake.call_count, 4)

    def test_identity_mismatch(self):
        outcome = run_scenario_generation(_request(conditions={"actor": "主人"}), self.fake_scope)
        trial = outcome.trial_request
        for altered in (
            replace(outcome, parent_request_id="other"),
            replace(outcome, trial_request=replace(trial, request_id=outcome.parent_request_id)),
            replace(outcome, trial_request=replace(trial, case_id="CASE-003")),
            replace(outcome, trial_request=replace(trial, conditions={})),
            replace(outcome, candidate=replace(outcome.candidate, request_id="other")),
            replace(outcome, candidate=replace(outcome.candidate, case_id="CASE-003")),
            replace(outcome, candidate=replace(outcome.candidate, raw_json=bytearray(self.raw))),
            replace(outcome, candidate=replace(outcome.candidate, raw_json=_fixture("003"))),
            replace(outcome, candidate=replace(outcome.candidate, raw_json=b" " * 131073)),
        ):
            with patch.object(scenario_store, "run_scenario_generation", return_value=altered):
                with self.assertRaisesRegex(ScenarioGenerationError, "^scenario_identity_mismatch$"):
                    self.store.generate_and_adopt(outcome.parent_request_id, trial.conditions, self.fake_scope)
            self.assertFalse(self.directory.exists())
        self.assertEqual(self.fake.call_count, 4)

    def test_sequential_ids_and_occupied_entries(self):
        first = self.adopt()
        self.fake = self.provider(_fixture("003"), "003")
        second = self.store.generate_and_adopt("next", None, self.fake_scope)
        self.assertEqual((first.case_id, second.case_id), ("CASE-002", "CASE-003"))
        self.assertEqual(self.store.load_adopted(first.case_id), first)
        self.assertEqual(self.store.load_adopted(second.case_id), second)
        (self.root / "CASE-004").write_bytes(b"occupied")
        (self.root / "CASE-005").mkdir()
        data = json.loads(_fixture())
        data["metadata"]["id"] = "CASE-006"
        self.fake = self.provider(_raw(data))
        self.assertEqual(self.adopt().case_id, "CASE-006")
        self.assertEqual((self.root / "CASE-004").read_bytes(), b"occupied")
        self.assertTrue((self.root / "CASE-005").is_dir())
        self.invalid("CASE-005")

    def test_concurrent_reservation(self):
        barrier = Barrier(2)

        assigned = local()

        def pipeline(request, open_provider, **kwargs):
            number = request.case_id[-3:]
            assigned.fake = self.provider(_fixture(number), number)
            barrier.wait(timeout=5)
            return run_scenario_generation(request, open_provider, **kwargs)

        @contextmanager
        def scope():
            yield assigned.fake

        def generate(name):
            return ScenarioStore(self.root).generate_and_adopt(name, None, scope)

        with patch.object(scenario_store, "run_scenario_generation", side_effect=pipeline):
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(generate, ("first", "second")))
        self.assertEqual({r.case_id for r in results}, {"CASE-002", "CASE-003"})
        for result in results:
            self.assertEqual(self.store.load_adopted(result.case_id), result)

    def test_exhaustion_and_invalid_inputs(self):
        with self.assertRaisesRegex(ScenarioGenerationError, "^invalid_conditions$"):
            self.store.generate_and_adopt("parent", {"unknown": "x"}, self.fake_scope)
        self.assertFalse(self.root.exists())
        self.root.mkdir()
        for n in range(2, 1000):
            (self.root / f"CASE-{n:03d}").touch()
        with self.assertRaisesRegex(ScenarioGenerationError, "^case_id_exhausted$"):
            self.adopt()
        self.assertEqual(self.fake.call_count, 0)

    def test_unsafe_paths_before_generation(self):
        self.root.write_bytes(b"occupied")
        with self.assertRaisesRegex(ScenarioGenerationError, "^scenario_storage_unavailable$"):
            self.adopt()
        self.assertEqual(self.root.read_bytes(), b"occupied")
        self.assertEqual(self.fake.call_count, 0)
        for value in ("CASE-000", "CASE-001", "CASE-1000", "case-002", "../CASE-002", "CASE-002/..",
                      "CASE-002\\scenario.json", "CASE-００２", None):
            self.invalid(value)
        self.root.unlink()
        with patch.object(Path, "lstat", return_value=SimpleNamespace(
            st_mode=0o040755, st_file_attributes=0x400,
        )), patch.object(Path, "mkdir"):
            with self.assertRaisesRegex(ScenarioGenerationError, "^scenario_storage_unavailable$"):
                self.adopt()
        self.assertEqual(self.fake.call_count, 0)

    def test_failed_writes_and_publication(self):
        original = scenario_store.os.replace
        for name in ("scenario.json", "manifest.json"):
            self.fake = self.provider(self.raw)

            def fail(source, target):
                if target.name == name:
                    raise OSError("private")
                original(source, target)

            with patch.object(scenario_store.os, "replace", side_effect=fail):
                with self.assertRaisesRegex(ScenarioGenerationError, "^scenario_storage_unavailable$"):
                    self.adopt()
            self.assertFalse(self.directory.exists())
            self.assertEqual(self.fake.call_count, 4)
        self.fake = self.provider(self.raw)
        with patch.object(scenario_store.os, "fsync", side_effect=OSError("private")):
            with self.assertRaisesRegex(ScenarioGenerationError, "^scenario_storage_unavailable$"):
                self.adopt()
        self.assertFalse(self.directory.exists())

    def test_incomplete_entries_not_repaired(self):
        result = self.adopt()
        saved = self.manifest.read_bytes()
        self.manifest.unlink()
        self.invalid()
        self.assertEqual(self.scenario.read_bytes(), result.raw_json)
        self.assertFalse(self.manifest.exists())
        self.manifest.write_bytes(saved)
        self.scenario.unlink()
        self.invalid()
        self.assertEqual(self.manifest.read_bytes(), saved)
        self.assertFalse(self.scenario.exists())

    def test_tampering_and_local_revalidation(self):
        self.adopt()
        manifest = json.loads(self.manifest.read_bytes())
        for raw in (self.raw + b" ", self.raw.replace(b"CASE-002", b"CASE-003"), b"x" * 131073):
            self.scenario.write_bytes(raw)
            self.invalid()
            self.assertEqual(self.scenario.read_bytes(), raw)
        for change in ({"metadata": {"id": "CASE-003"}}, {"metadata": {"source": "fixed"}},
                       {"world": {"setting": "別邸"}}):
            data = json.loads(self.raw)
            for key, values in change.items():
                data[key].update(values)
            raw = _raw(data)
            self.scenario.write_bytes(raw)
            self.manifest.write_bytes(_raw(dict(manifest, sha256=sha256(raw).hexdigest(), size=len(raw))))
            self.invalid()
        self.assertEqual(self.fake.call_count, 4)

    def test_invalid_manifest(self):
        self.adopt()
        manifest = json.loads(self.manifest.read_bytes())
        for update in ({"version": True}, {"version": 2}, {"size": True}, {"size": 0}, {"sha256": "0" * 64},
                       {"source": "fixed"}, {"case_id": "CASE-001"}, {"conditions": None},
                       {"conditions": {"actor": "執事"}}, {"parent_request_id": "bad id"},
                       {"trial_request_id": "parent_private"}, {"unknown": 0}):
            self.manifest.write_bytes(_raw(dict(manifest, **update)))
            self.invalid()
        for raw in (b"{}", b"[]", b"\xff", b" " * 16385, b'{"version":1,' + _raw(manifest)[1:],
                    _raw(dict(manifest, conditions={"actor": "主人"})).replace(
                        b'"actor":', b'"actor":"x","actor":')):
            self.manifest.write_bytes(raw)
            self.invalid()

    def test_cancellation_during_generation(self):
        cancelled = Event()
        cancelled.set()
        with self.assertRaisesRegex(ScenarioGenerationError, "^cancelled$"):
            self.adopt(cancelled=cancelled)
        self.assertFalse(self.root.exists())
        cancelled = Event()
        gate = ResponseGate(deliver_after_cancel=True)
        self.fake = FakeLLM({LLMRole.SCENARIO_GENERATOR: [replace(_success(self.raw.decode()), gate=gate)]})
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.adopt, cancelled=cancelled)
            try:
                self.assertTrue(gate.wait_until_started())
                cancelled.set()
            finally:
                gate.release()
            with self.assertRaisesRegex(ScenarioGenerationError, "^cancelled$"):
                future.result(timeout=5)
        self.assertFalse(self.directory.exists())
        self.assertEqual(self.fake.call_count, 1)

    def test_cancellation_at_commit_boundary(self):
        cancelled = Event()
        prepare = scenario_store._prepare

        def before(*args):
            prepare(*args)
            if args[0].name == "manifest.json.tmp":
                self.invalid()
                cancelled.set()

        with patch.object(scenario_store, "_prepare", side_effect=before):
            with self.assertRaisesRegex(ScenarioGenerationError, "^cancelled$"):
                self.adopt(cancelled=cancelled)
        self.assertFalse(self.directory.exists())
        self.fake = self.provider(self.raw)
        cancelled = Event()
        original = scenario_store.os.replace

        def after(source, target):
            original(source, target)
            if target == self.manifest:
                cancelled.set()

        with patch.object(scenario_store.os, "replace", side_effect=after):
            result = self.adopt(cancelled=cancelled)
        self.assertTrue(cancelled.is_set())
        self.assertEqual(self.store.load_adopted(result.case_id), result)

    def test_fallback_and_private_immutable_results(self):
        self.fake = FakeLLM({LLMRole.SCENARIO_GENERATOR: [_success("{")] * 4})
        fallback = self.adopt()
        self.assertIsInstance(fallback, FallbackOutcome)
        self.assertEqual((fallback.case_id, fallback.notification_code), ("CASE-001", "scenario_generation_fallback"))
        self.assertEqual(fallback.notification_text, "シナリオの生成に失敗したため、固定事件に切り替えます。")
        self.assertEqual(self.fake.call_count, 4)
        self.assertFalse(self.directory.exists())
        self.fake = self.provider(self.raw)
        result = self.adopt()
        for value in (result, fallback):
            with self.assertRaises(FrozenInstanceError):
                value.raw_json = b""
            self.assertFalse(hasattr(value, "__dict__"))
            for secret in ("parent_private", "trial-", "truth", "主人"):
                self.assertNotIn(secret, repr(value))
