"""Adopt only the direct result of a trusted generation pipeline invocation."""

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
from threading import Event

from bridge.provider_contract import LLMProvider
from game.generated_scenario_validation import validate_generated_scenario
from game.scenario_generation import (
    MAX_CANDIDATE_BYTES, ScenarioGenerationError, ScenarioGenerationRequest, UnvalidatedScenarioCandidate,
)
from game.scenario_generation_pipeline import FallbackOutcome, GeneratedOutcome, run_scenario_generation
from game.scenario_schema import _unique_object

_DEFAULT_ROOT = Path(__file__).resolve().parents[1] / "scenarios" / "generated"
_MANIFEST_LIMIT = 16_384
_KEYS = {"version", "case_id", "source", "parent_request_id", "trial_request_id", "conditions", "sha256", "size"}


@dataclass(frozen=True, slots=True)
class AdoptedScenario:
    case_id: str
    raw_json: bytes = field(repr=False)
    sha256: str
    parent_request_id: str = field(repr=False)
    trial_request_id: str = field(repr=False)


def _check_cancelled(cancelled: Event | None) -> None:
    if cancelled is not None and cancelled.is_set():
        raise ScenarioGenerationError("cancelled")


def _check_path(path: Path, *, directory: bool) -> None:
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError


def _read(path: Path, limit: int) -> bytes:
    _check_path(path, directory=False)
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError
    return data


def _prepare(path: Path, data: bytes, owned: list[Path]) -> None:
    with path.open("xb") as stream:
        owned.append(path)
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    if _read(path, len(data)) != data:
        raise ValueError


def _cleanup(directory: Path, owned: list[Path]) -> None:
    try:
        _check_path(directory, directory=True)
    except (OSError, ValueError):
        return
    for path in reversed(owned):
        try:
            path.unlink()
        except OSError:
            pass
    try:
        directory.rmdir()
    except OSError:
        pass


def _verified(parent: ScenarioGenerationRequest, outcome: GeneratedOutcome) -> AdoptedScenario:
    try:
        trial = outcome.trial_request
        candidate = outcome.candidate
        if (type(trial) is not ScenarioGenerationRequest or outcome.parent_request_id != parent.request_id
                or trial.request_id == parent.request_id
                or trial.case_id != parent.case_id or trial.conditions != parent.conditions
                or candidate.request_id != trial.request_id or candidate.case_id != trial.case_id
                or type(candidate.raw_json) is not bytes or len(candidate.raw_json) > MAX_CANDIDATE_BYTES):
            raise ValueError
        checked = validate_generated_scenario(
            trial, UnvalidatedScenarioCandidate(candidate.request_id, candidate.case_id, candidate.raw_json),
        )
        if checked.raw_json is not candidate.raw_json:
            raise ValueError
        return AdoptedScenario(parent.case_id, candidate.raw_json, sha256(candidate.raw_json).hexdigest(),
                               parent.request_id, trial.request_id)
    except Exception:
        raise ScenarioGenerationError("scenario_identity_mismatch") from None


def _manifest(result: AdoptedScenario, parent: ScenarioGenerationRequest) -> bytes:
    data = json.dumps({
        "version": 1, "case_id": result.case_id, "source": "generated",
        "parent_request_id": result.parent_request_id, "trial_request_id": result.trial_request_id,
        "conditions": dict(parent.conditions), "sha256": result.sha256, "size": len(result.raw_json),
    }, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(data) > _MANIFEST_LIMIT:
        raise ValueError
    return data


class ScenarioStore:
    """The root is trusted application configuration, never a model or IPC input."""

    def __init__(self, root: Path = _DEFAULT_ROOT) -> None:
        self._root = Path(root).absolute()

    def _check_root(self, *, create: bool) -> None:
        if ".." in self._root.parts:
            raise ValueError
        for path in (*reversed(self._root.parents), self._root):
            try:
                _check_path(path, directory=True)
            except FileNotFoundError:
                if not create:
                    raise
                try:
                    path.mkdir()
                except FileExistsError:
                    pass  # Another request created the same parent.
                _check_path(path, directory=True)

    def _reserve(self, cancelled: Event | None) -> Path:
        self._check_root(create=True)
        for number in range(2, 1000):
            _check_cancelled(cancelled)
            path = self._root / f"CASE-{number:03d}"
            try:
                path.mkdir()
            except FileExistsError:
                continue
            return path
        raise ScenarioGenerationError("case_id_exhausted")

    def generate_and_adopt(
        self,
        request_id: str,
        conditions: Mapping[str, str] | None,
        open_provider: Callable[[], AbstractContextManager[LLMProvider]],
        *,
        cancelled: Event | None = None,
        observe: Callable | None = None,
        method: str | None = None,
        control=None,
    ) -> AdoptedScenario | FallbackOutcome:
        """Reserve an ID, validate the direct outcome and publish its manifest last."""
        _check_cancelled(cancelled)
        # Validate and snapshot inputs before reserving an ID. This probe is never sent.
        inputs = ScenarioGenerationRequest(request_id, "CASE-002", conditions)
        try:
            directory = self._reserve(cancelled)
        except ScenarioGenerationError:
            raise
        except Exception:
            raise ScenarioGenerationError("scenario_storage_unavailable") from None

        owned: list[Path] = []
        committed = False
        try:
            parent = ScenarioGenerationRequest(inputs.request_id, directory.name, inputs.conditions)
            _check_cancelled(cancelled)
            outcome = run_scenario_generation(parent, open_provider, cancelled=cancelled, observe=observe,
                                              method=method, control=control, store_root=self._root)
            _check_cancelled(cancelled)
            if type(outcome) is FallbackOutcome:
                if method is not None or outcome.parent_request_id != parent.request_id:
                    raise ScenarioGenerationError("scenario_identity_mismatch")
                return outcome
            if type(outcome) is not GeneratedOutcome:
                raise ScenarioGenerationError("scenario_identity_mismatch")
            if (outcome.prose is None) != (method is None):
                raise ScenarioGenerationError("scenario_identity_mismatch")
            result = _verified(parent, outcome)
            if outcome.prose is not None:
                prose = outcome.prose
                if (prose.method != method or prose.request_id != result.trial_request_id
                        or prose.candidate.raw_json is not result.raw_json or prose.candidate_sha256 != result.sha256
                        or sha256(prose.response_bytes).hexdigest() != prose.response_sha256
                        or outcome.generation_calls != 1 or outcome.reviewer_calls != 3):
                    raise ScenarioGenerationError("scenario_identity_mismatch")
            _check_cancelled(cancelled)
            self._check_root(create=False)
            _check_path(directory, directory=True)
            manifest = _manifest(result, parent)
            _check_cancelled(cancelled)
            for name, data in (("scenario.json", result.raw_json), ("manifest.json", manifest)):
                target = directory / name
                temp = directory / (name + ".tmp")
                _prepare(temp, data, owned)
                if os.path.lexists(target):
                    raise ValueError
                if name == "manifest.json":
                    _check_cancelled(cancelled)
                os.replace(temp, target)
                owned[-1] = target
            committed = True
            return result
        except ScenarioGenerationError:
            raise
        except Exception:
            _check_cancelled(cancelled)
            raise ScenarioGenerationError("scenario_storage_unavailable") from None
        finally:
            if not committed:
                _cleanup(directory, owned)

    def load_adopted(self, case_id: str) -> AdoptedScenario:
        """Verify an existing pair locally without repairing it or calling a provider."""
        try:
            if type(case_id) is not str or not re.fullmatch(r"CASE-[0-9]{3}", case_id) or case_id < "CASE-002":
                raise ValueError
            self._check_root(create=False)
            directory = self._root / case_id
            _check_path(directory, directory=True)
            manifest = json.loads(_read(directory / "manifest.json", _MANIFEST_LIMIT).decode("utf-8"),
                                  object_pairs_hook=_unique_object)
            if (type(manifest) is not dict or manifest.keys() != _KEYS
                    or type(manifest["version"]) is not int or manifest["version"] != 1
                    or manifest["case_id"] != case_id or manifest["source"] != "generated"
                    or type(manifest["conditions"]) is not dict or type(manifest["size"]) is not int):
                raise ValueError
            parent = ScenarioGenerationRequest(manifest["parent_request_id"], case_id, manifest["conditions"])
            trial = ScenarioGenerationRequest(manifest["trial_request_id"], case_id, parent.conditions)
            if trial.request_id == parent.request_id:
                raise ValueError
            raw = _read(directory / "scenario.json", MAX_CANDIDATE_BYTES)
            digest = sha256(raw).hexdigest()
            if len(raw) != manifest["size"] or digest != manifest["sha256"]:
                raise ValueError
            validate_generated_scenario(trial, UnvalidatedScenarioCandidate(trial.request_id, case_id, raw))
            return AdoptedScenario(case_id, raw, digest, parent.request_id, trial.request_id)
        except Exception:
            raise ScenarioGenerationError("stored_scenario_invalid") from None
