"""Process-local limits for an explicitly selected VM-6l trial phase."""

from collections import Counter
from types import MappingProxyType
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
import os
import re
import json
from pathlib import Path
from threading import Event, RLock
from time import monotonic

from bridge.provider_contract import LLMRole, PROSE_METHOD
from game.scenario_generation_prompt import _SCHEMA_SHA256, generation_format, generator_options, PROSE_FORMAT_SHA256
from game.scenario_semantic_review import _CODES
from game.scenario_validation import reference_diagnostic as safe_reference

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


def generator_input(prompt: str, options: dict, method=None) -> int:
    estimate = estimate_input(prompt + generation_format(options, method))
    if estimate > _INPUT_LIMIT:
        raise ValueError("input_limit")
    return estimate


@dataclass(frozen=True, slots=True)
class P2Continuation:
    """One explicitly selected trial within a trusted, independently approved batch."""

    trial_id: str
    case_id: str
    generator_limit: int
    reviewer_limit: int
    previous_sha256: str | None = None
    approval_sha256: str | None = None
    launcher_sha256: str | None = None
    base: str | None = None
    number: int = 1
    confirmed_previous: bool = False
    method: str | None = None
    private_diagnostics: bool = False
    _consumed: bool = field(default=False, init=False, repr=False, compare=False)

    def __post_init__(self):
        if (self.method not in (None, PROSE_METHOD) or type(self.private_diagnostics) is not bool
                or (self.private_diagnostics and self.method != PROSE_METHOD)
                or (self.method == PROSE_METHOD and self.number != 1)):
            raise ValueError("invalid generation scope")
        if (type(self.trial_id) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", self.trial_id)
                or type(self.number) is not int or not 1 <= self.number <= 3
                or type(self.confirmed_previous) is not bool or self.confirmed_previous != (self.number > 1)
                or self.case_id != "CASE-002"
                or type(self.generator_limit) is not int or self.generator_limit != 1
                or type(self.reviewer_limit) is not int or not 0 <= self.reviewer_limit <= 3):
            raise ValueError("invalid continuation scope")


def _p2_directory() -> Path:
    # A single per-user ledger, independent of the checkout and requested output directory.
    return Path.home() / ".voicemystery" / "trial-control"


# All three historical trials are immutable. Only the R08 terminal can start a batch.
_R02_ID = "VM-6l-P2-R02-20270101-01"
_R02_SHA256 = {
    "log": "6d2765ef1ba1cbbd233bdf80703b3e8901b4691c9f19ab1ff2b298e462db7610",
    "registration": "63b300652ea577d27a5719d550baae7f5a81b46a40e1dc9e62b75a3ea8d26b7d",
    "external": "a636d0198253cf40d3b0e3c7a8c5f90e0d43c171194d7867a4007d0eb13bcbd7",
    "approval": "5dfe2002ab10966dc994adf36e4cd3f25c6f9198465aab91dcd3a0fb2eff5751",
    "local": "9069f11e1d8e99deeefdffcc2b61b4a6ad2beab002315072a5672cf96452fd1c",
}
_R05_ID = "VM-6l-P2-R05-20270101-01"
_R05_SHA256 = {
    "log": "c29a0619957847fdd03a91ed0cd83c7923dcdfdc2a32924abe85d2f042bfbf1d",
    "consumed": "8d6ee884cb1337e7663c2c8e53fd652172f801320760de34e06c4aafb469b6ba",
    "approval": "536629b364e2ad93b0f78aa6e29e2e17636a59b0bb91b3f6c7ce0765c9291e62",
    "registration": "15efd8270b66096bb078588fee1b483407e8bb5d7a67081b04b69efc7edb60f0",
}
_R08_ID = "VM-6l-P2-R08-20270102-01"
_R08_SHA256 = {
    "log": "e21141b0c7756da3d7532df5b002b799e4a618d4c5fe8c948bc9e8007834a420",
    "consumed": "9c8ee1bbfb24e7612f9d8608738c68d1251811edff175df3e957f873e9eeab00",
    "approval": "3073450154e2f49fcefb5deeb56e74ea2902687ed7da78f930454d237c331dcc",
    "registration": "6d68c889e8e9dab8f85f91e0906e03fd796ce67b9a0f0944f9f5617014b27fca",
}
_PRIOR_CALLS = 11
_PRIOR_REMAINING = 457_398_375
_BATCH_CALLS = 12
_BATCH_RESERVE = 100_512_000
_BATCH_NAME = "VM-6l-P2-batch"
_ASSETS = (
    "bridge/trial_control.py", "bridge/session_ipc.py", "bridge/framework_runtime.py",
    "bridge/config.py", "bridge/provider_contract.py", "bridge/text_conversation.py",
    "game/scenario_generation.py", "game/scenario_generation_prompt.py",
    "game/scenario-generation.schema.json", "game/scenario_schema.py", "game/scenario_validation.py",
    "game/generated_scenario_validation.py", "game/scenario_generation_pipeline.py",
    "game/scenario_semantic_review.py", "game/scenario_fairness_review.py",
    "game/scenario_disclosure_review.py", "game/scenario_reachability.py",
    "game/scenario_store.py", "game/disclosure_rules.py", "game/scenario_assets.py",
)
_ADDITIONAL_LIMIT = 33_504_000


def _ledger_directory() -> Path:
    return Path(os.environ["LOCALAPPDATA"]) / "VoiceMystery" / "P2ApprovalLedger"


def _canonical(data: dict) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode("ascii")


def _regular(path: Path, *, directory=False):
    expected_type = path.is_dir() if directory else path.is_file()
    if not path.is_absolute() or path.resolve(strict=True) != path or path.is_symlink() or not expected_type:
        raise ValueError("invalid P2 path")
    for part in (path, *path.parents):
        if getattr(part.lstat(), "st_file_attributes", 0) & 0x400:
            raise ValueError("P2 reparse point")


def _read(path: Path, digest: str) -> bytes:
    _regular(path)
    data = path.read_bytes()
    if sha256(data).hexdigest() != digest:
        raise ValueError("P2 evidence mismatch")
    return data


def _exclusive(path: Path, data: bytes):
    with path.open("xb") as stream:
        if stream.write(data) != len(data):
            raise OSError("incomplete consumption record")
        stream.flush()
        os.fsync(stream.fileno())
    if path.read_bytes() != data:
        raise OSError("consumption verification failed")


def _verify_previous():
    directory = _p2_directory()
    authority = directory.parent / "trial-authority"
    ledger = _ledger_directory()
    for folder in (directory, authority, ledger):
        _regular(folder, directory=True)
    previous = {
        "log": directory / "VM-6l-P2.jsonl",
        "registration": ledger / f"{_R02_ID}.registration.json",
        "external": ledger / f"{_R02_ID}.consumed.json",
        "approval": authority / "VM-6l-P2-R02.approval.json",
        "local": authority / "VM-6l-P2-R02.consumed",
    }
    data = {key: _read(path, _R02_SHA256[key]) for key, path in previous.items()}
    rows = [json.loads(line) for line in data["log"].splitlines()]
    start, terminal = rows[0], rows[-1]
    scope = json.loads(data["approval"])
    registered = json.loads(data["registration"])
    external = json.loads(data["external"])
    local = json.loads(data["local"])
    if (start.get("event") != "continuation" or start.get("trial_id") != _R02_ID
            or start.get("case_id") != "CASE-002" or start.get("adopted") != 0
            or terminal.get("event") != "stop" or terminal.get("reason") != "diagnostic_rejected"
            or terminal.get("calls") != 9 or terminal.get("remaining_nano_usd") != 487_096_500
            or any(row.get("event") == "started" for row in rows)
            or scope.get("trial_id") != _R02_ID or scope.get("case_id") != "CASE-002"
            or scope.get("conditions") != {} or scope.get("generator_limit") != 1
            or scope.get("reviewer_limit") != 3 or scope.get("total_limit") != 4
            or any(registered.get(k) != v for k, v in scope.items())
            or external.get("trial_id") != _R02_ID or external.get("status") != "CONSUMED"
            or external.get("registration_sha256") != _R02_SHA256["registration"]
            or local.get("scope") != scope
            or any(record.get("approval_sha256") != _R02_SHA256["approval"]
                   for record in (registered, external, local))):
        raise ValueError("P2 predecessor mismatch")


def _verify_r05(directory, authority, ledger):
    previous = _R02_SHA256["log"]
    approval = _R05_SHA256["approval"]
    registration = _R05_SHA256["registration"]
    log = _read(directory / "VM-6l-P2-next.jsonl", _R05_SHA256["log"])
    rows = [json.loads(line) for line in log.splitlines()]
    start, terminal = rows[0], rows[-1]
    scope = dict(format="VM-P2-next-v1", trial_id=_R05_ID,
                 base="af8911205f8677355136b540be388083b3cc4f45",
                 case_id="CASE-002", conditions={}, provider="openai", model=MODEL,
                 generator_limit=1, reviewer_limit=3, total_limit=4,
                 max_additional_nano_usd=_ADDITIONAL_LIMIT, previous_sha256=previous,
                 launcher_sha256="1984dc1e4c5725b1927259b76bd5f1cf7056fc19cedf7cbd8e7be09dafa27140",
                 schema_sha256=_SCHEMA_SHA256)
    original = _read(authority / "VM-6l-P2-next.approval.json", approval)
    registered = _read(ledger / f"{_R05_ID}.registration.json", registration)
    external = _read(ledger / f"{previous}.next.consumed.json", _R05_SHA256["consumed"])
    local = _read(authority / "VM-6l-P2-next.consumed", _R05_SHA256["consumed"])
    consumed = json.loads(external)
    expected_start = dict(event="continuation", phase="P2", case=None, model=MODEL, calls=9,
                          remaining_nano_usd=487_096_500, trial_id=_R05_ID, case_id="CASE-002",
                          previous_sha256=previous, approval_sha256=approval, base=scope["base"],
                          prior_generator=7, prior_reviewer=2, prior_reserved_nano_usd=112_903_500,
                          adopted=0, generator_limit=1, reviewer_limit=3)
    expected_terminal = dict(event="stop", phase="P2", case=1, model=MODEL, calls=10,
                             remaining_nano_usd=472_288_500, reason="diagnostic_rejected")
    if (_canonical(start) != _canonical(expected_start) or _canonical(terminal) != _canonical(expected_terminal)
            or any(row.get("event") in ("started", "stop", "continuation") for row in rows[1:-1])
            or original != _canonical(scope)
            or registered != _canonical(dict(scope, approval_sha256=approval, status="REGISTERED_UNUSED"))
            or external != local or consumed.get("status") != "CONSUMED"
            or consumed.get("trial_id") != _R05_ID or consumed.get("previous_sha256") != previous
            or consumed.get("registration_sha256") != registration or consumed.get("approval_sha256") != approval):
        raise ValueError("P2 R05 predecessor mismatch")


def _verify_r08(directory, authority, ledger):
    previous = _R05_SHA256["log"]
    pins = _R08_SHA256
    log = _read(directory / "VM-6l-P2-after-r05.jsonl", pins["log"])
    rows = [json.loads(line) for line in log.splitlines()]
    scope = dict(format="VM-P2-after-r05-v1", trial_id=_R08_ID,
                 base="a4d3ed7870b0707a7503c7bda8658a7a069cca1c",
                 case_id="CASE-002", conditions={}, provider="openai", model=MODEL,
                 generator_limit=1, reviewer_limit=3, total_limit=4,
                 max_additional_nano_usd=_ADDITIONAL_LIMIT, previous_sha256=previous,
                 launcher_sha256="5b558d1d9db33a71192028885dce64b5437305e2d97fbbd886fed5e1af2b2ed8",
                 schema_sha256=_SCHEMA_SHA256)
    original = _read(authority / "VM-6l-P2-after-r05.approval.json", pins["approval"])
    registered = _read(ledger / f"{_R08_ID}.registration.json", pins["registration"])
    external = _read(ledger / f"{previous}.next.consumed.json", pins["consumed"])
    local = _read(authority / "VM-6l-P2-after-r05.consumed", pins["consumed"])
    consumed = json.loads(external)
    start = dict(event="continuation", phase="P2", case=None, model=MODEL, calls=10,
                 remaining_nano_usd=472_288_500, trial_id=_R08_ID, case_id="CASE-002",
                 previous_sha256=previous, approval_sha256=pins["approval"], base=scope["base"],
                 prior_generator=8, prior_reviewer=2, prior_reserved_nano_usd=127_711_500,
                 adopted=0, generator_limit=1, reviewer_limit=3)
    stop = dict(event="stop", phase="P2", case=1, model=MODEL, calls=_PRIOR_CALLS,
                remaining_nano_usd=_PRIOR_REMAINING, reason="diagnostic_rejected")
    if (_canonical(rows[0]) != _canonical(start) or _canonical(rows[-1]) != _canonical(stop)
            or any(row.get("event") in ("started", "stop", "continuation") for row in rows[1:-1])
            or original != _canonical(scope)
            or registered != _canonical(dict(scope, approval_sha256=pins["approval"], status="REGISTERED_UNUSED"))
            or external != local or consumed.get("status") != "CONSUMED"
            or consumed.get("trial_id") != _R08_ID or consumed.get("previous_sha256") != previous
            or consumed.get("registration_sha256") != pins["registration"]
            or consumed.get("approval_sha256") != pins["approval"]):
        raise ValueError("P2 R08 predecessor mismatch")


_PROSE_BATCH = "VM-6l-P2-prose"
_R11_LOGS = ('ec17303634940e23d05d95a2ea6b92ae8051f4bfc3feed43654126988780ad9f', 'a79c9c8cfab8d83e88908fb11d7c7303328fe1f6a9895ea382b14975671b61e8', '95d04524eca7acac81d9aaab5d1da06c38ab61faa8f5c9f5a4b77271e6299902')
_R11_RECEIPTS = ('a20b691e80fda22319973eff1f3f68e97a995466b201afa37a501529811ace19', '14ca7a034439cba2de39596e69c6edcb0d84a006f5872afb7a9ecc23c66078d1', 'd1ad0691aa37668140b8963745c7cc1d911e711b6a479f186016189ad356edef')
_R11_BALANCE = (16, 401_783_250, 12, 4, 198_216_750)


def _batch_name(grant):
    return _PROSE_BATCH if grant.method == PROSE_METHOD else _BATCH_NAME


def _log_name(number, grant=None):
    name = _BATCH_NAME if grant is None else _batch_name(grant)
    return f"{name}-{number}.jsonl"


def _asset_pins(method=None):
    root = Path(__file__).resolve().parents[1]
    assets = _ASSETS
    if method == PROSE_METHOD:
        assets += ("game/scenario_prose.py", "game/scenario_skeleton.py",
                   "game/game_session.py", "bridge/private_diagnostics.py")
    return {name: sha256((root / name).read_bytes()).hexdigest() for name in assets}


def _verify_r11(directory, authority, ledger, logs, local, allowed):
    """Pin the closed batch as history. Never reauthorize its IDs or replay its reservations."""
    approval = f"{_BATCH_NAME}.approval.json"
    registration = f"{_BATCH_NAME}.registration.json"
    raw = _read(authority / approval, "f7dd4cf34cfd796fe0e74a772d812556b44a577a56b41e813945635d77a2b47d")
    _read(ledger / registration, "12521d4d82461a05d705ebfd1246f2c6f383ba5aee9ae7a0a4ceaac90aa627be")
    local.add(approval)
    allowed.add(registration)
    previous = _R08_SHA256["log"]
    for number, (digest, receipt) in enumerate(zip(_R11_LOGS, _R11_RECEIPTS), 1):
        name = f"{_BATCH_NAME}-{number}"
        branch = f"{previous}.next.consumed.json"
        seal = f"{name}.rejected.json"
        _read(directory / f"{name}.jsonl", digest)
        _read(authority / f"{name}.consumed", receipt)
        _read(ledger / branch, receipt)
        _regular(ledger / seal)
        if (ledger / seal).read_bytes() != _canonical(dict(log_sha256=digest, receipt_sha256=receipt)):
            raise ValueError("P2 R11 seal mismatch")
        logs.add(f"{name}.jsonl")
        local.add(f"{name}.consumed")
        allowed.update((branch, seal))
        previous = digest
    return json.loads(raw)["trial_ids"]


def _check_deadline(expires):
    if type(expires) is not str or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", expires):
        raise ValueError("invalid P2 expiry")
    if datetime.now(timezone.utc) >= datetime.fromisoformat(expires):
        raise ValueError("P2 approval expired")


def _batch(grant, authority, ledger):
    if (type(grant) is not P2Continuation or grant.reviewer_limit != 3
            or not all(type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value)
                       for value in (grant.approval_sha256, grant.launcher_sha256, grant.previous_sha256))
            or type(grant.base) is not str or not re.fullmatch(r"[0-9a-f]{40}", grant.base)):
        raise ValueError("new P2 approval required")
    name = _batch_name(grant)
    approval = authority / f"{name}.approval.json"
    registration = ledger / f"{name}.registration.json"
    raw = _read(approval, grant.approval_sha256)
    scope = json.loads(raw)
    ids = scope.get("trial_ids")
    if (type(ids) is not list or not grant.number <= len(ids) <= 3
            or any(type(i) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", i) for i in ids)
            or len({i.casefold() for i in [*ids, _R02_ID, _R05_ID, _R08_ID]}) != len(ids) + 3
            or ids[grant.number - 1] != grant.trial_id):
        raise ValueError("invalid P2 trial sequence")
    _check_deadline(scope.get("expires_at"))
    expected = dict(format="VM-P2-batch-v1", trial_ids=ids, expires_at=scope["expires_at"],
                    base=grant.base, case_id="CASE-002", conditions={}, provider="openai", model=MODEL,
                    generator_limit=1, reviewer_limit=3, total_limit=4 * len(ids),
                    max_additional_nano_usd=_ADDITIONAL_LIMIT * len(ids),
                    per_trial_nano_usd=_ADDITIONAL_LIMIT, input_limit=8000, generator_output_limit=8192,
                    reviewer_output_limit=2048, previous_sha256=_R08_SHA256["log"],
                    launcher_sha256=grant.launcher_sha256, schema_sha256=_SCHEMA_SHA256, assets=_asset_pins())
    if grant.method == PROSE_METHOD:
        if len(ids) != 1:
            raise ValueError("one prose trial required")
        expected.update(format="VM-P2-prose-v1", method=PROSE_METHOD, skeleton_version="study-transfer-v1",
                        private_diagnostics=grant.private_diagnostics, previous_sha256=_R11_LOGS[-1],
                        schema_sha256=PROSE_FORMAT_SHA256, assets=_asset_pins(grant.method))
    if raw != _canonical(expected):
        raise ValueError("P2 approval scope mismatch")
    _regular(registration)
    registered = registration.read_bytes()
    if registered != _canonical(dict(expected, approval_sha256=grant.approval_sha256, status="REGISTERED_UNUSED")):
        raise ValueError("P2 registration mismatch")
    return scope, sha256(registered).hexdigest()


def _receipt(grant, registration, number, trial_id, previous):
    return dict(status="CONSUMED", number=number, trial_id=trial_id, approval_sha256=grant.approval_sha256,
                previous_sha256=previous, registration_sha256=registration)


def _read_receipt(path, expected):
    _regular(path)
    data = path.read_bytes()
    actual = json.loads(data)
    operator, timestamp = actual.pop("operator", None), actual.pop("consumed_at", None)
    if (not _valid_operator(operator) or type(timestamp) is not str
            or datetime.fromisoformat(timestamp).tzinfo is None
            or data != _canonical(dict(expected, operator=operator, consumed_at=timestamp))):
        raise ValueError("P2 consumption mismatch")
    return data


@dataclass(frozen=True)
class _Balance:
    calls: int = _PRIOR_CALLS
    remaining: int = _PRIOR_REMAINING
    generator: int = 9
    reviewer: int = 2
    reserved: int = 142_601_625


def _start_fields(grant, number, trial_id, previous, balance):
    details = dict(method=grant.method, private_diagnostics=grant.private_diagnostics) if grant.method else {}
    return dict(number=number, trial_id=trial_id, case_id=grant.case_id, previous_sha256=previous, **details,
                approval_sha256=grant.approval_sha256, base=grant.base, prior_generator=balance.generator,
                prior_reviewer=balance.reviewer, prior_reserved_nano_usd=balance.reserved,
                adopted=0, generator_limit=1, reviewer_limit=3)


def _rejected_log(data, grant, number, trial_id, previous, balance):
    """Only fully accounted, normally rejected attempts can be followed by another trial."""
    rows = [json.loads(line) for line in data.splitlines()]
    start = dict(event="continuation", phase="P2", case=None, model=MODEL, calls=balance.calls,
                 remaining_nano_usd=balance.remaining, **_start_fields(grant, number, trial_id, previous, balance))
    if (len(rows) < 6 or _canonical(rows[0]) != _canonical(start)
            or rows[1]["event"] != "case" or rows[-1]["event"] != "stop"
            or rows[-1]["reason"] != "diagnostic_rejected" or rows[-2]["event"] != "validation"
            or rows[-2]["result"] != "fail" or rows[-2]["action"] != "stop"):
        raise ValueError("P2 terminal is not continuable")
    calls, remaining, pending = balance.calls, balance.remaining, None
    validations = [row for row in rows if row["event"] == "validation"]
    stages = [row["stage"] for row in validations]
    order = ["generation", "structure", "references_assets_constraints", "reachability",
             "semantic", "fairness", "disclosure"]
    if grant.method and stages == ["generation"] and rows[-2]["code"] not in {
            "invalid_prose_bytes", "invalid_prose_fields", "invalid_prose_text",
            "invalid_prose_json", "duplicate_prose_field"}:
        raise ValueError("P2 generation failure not continuable")
    if stages != order[:len(stages)] and stages != ["generation", "references_assets_constraints"]:
        raise ValueError("invalid P2 validation order")
    for row in rows[1:]:
        event = row["event"]
        if event == "reserved":
            index = calls - balance.calls
            role = LLMRole.SCENARIO_GENERATOR if index == 0 else LLMRole.SCENARIO_REVIEWER
            estimate = row["input_estimate"]
            output = OUTPUT_LIMITS[role]
            if (pending is not None or index >= 4 or row["role"] != role.value or row["trial"] != 1
                    or type(estimate) is not int or not 0 <= estimate <= _INPUT_LIMIT
                    or row["output_limit"] != output or row["reserved_nano_usd"] != 3 * (estimate * 125 + output * 500)):
                raise ValueError("invalid P2 reservation")
            calls += 1
            remaining -= row["reserved_nano_usd"]
            pending = row
        elif event == "finished":
            if (pending is None or row["reason"] != "stop" or any(row[k] != pending[k] for k in
                    ("role", "trial", "output_limit", "input_estimate", "reserved_nano_usd"))):
                raise ValueError("invalid P2 response")
            pending = None
        elif (event == "validation" and row is not rows[-2] and row["result"] == "pass"):
            pass
        elif row is not rows[1] and row is not rows[-2] and row is not rows[-1]:
            raise ValueError("unexpected P2 event")
        if (row["calls"] != calls or row["remaining_nano_usd"] != remaining or row["phase"] != "P2"
                or row["case"] != 1 or row["model"] != MODEL):
            raise ValueError("P2 balance mismatch")
    count = calls - balance.calls
    spent = balance.remaining - remaining
    expected_calls = 1 + max(0, order.index(stages[-1]) - 3)
    initial = _Balance(*_R11_BALANCE) if grant.method else _Balance()
    if (pending is not None or count != expected_calls or spent > _ADDITIONAL_LIMIT
            or calls - initial.calls > _BATCH_CALLS or initial.remaining - remaining > _BATCH_RESERVE):
        raise ValueError("P2 batch limit")
    return _Balance(calls, remaining, balance.generator + 1, balance.reviewer + count - 1, balance.reserved + spent)


def _verify_scope(grant: P2Continuation, *, consumed: bool, starting: bool = False, finishing: bool = False):
    _verify_previous()
    directory = _p2_directory()
    authority = directory.parent / "trial-authority"
    ledger = _ledger_directory()
    _verify_r05(directory, authority, ledger)
    _verify_r08(directory, authority, ledger)
    scope, registration = _batch(grant, authority, ledger)
    name = _batch_name(grant)
    logs = {"VM-6l-P2.jsonl", "VM-6l-P2-next.jsonl", "VM-6l-P2-after-r05.jsonl"}
    local = {f"{name}.{suffix}" for name in ("VM-6l-P2-R02", "VM-6l-P2-next", "VM-6l-P2-after-r05")
             for suffix in ("approval.json", "consumed")}
    local.add(f"{name}.approval.json")
    allowed = {f"{_R02_ID}.registration.json", f"{_R02_ID}.consumed.json", f"{_R05_ID}.registration.json",
               f"{_R08_ID}.registration.json", f"{name}.registration.json",
               _R02_SHA256["log"] + ".next.consumed.json", _R05_SHA256["log"] + ".next.consumed.json"}
    previous, balance = _R08_SHA256["log"], _Balance()
    if grant.method == PROSE_METHOD:
        prior_ids = _verify_r11(directory, authority, ledger, logs, local, allowed)
        if grant.trial_id.casefold() in {item.casefold() for item in prior_ids}:
            raise ValueError("P2 trial ID already used")
        previous, balance = _R11_LOGS[-1], _Balance(*_R11_BALANCE)
    for number, trial_id in enumerate(scope["trial_ids"][:grant.number - 1], 1):
        branch = ledger / f"{previous}.next.consumed.json"
        receipt = _read_receipt(branch, _receipt(grant, registration, number, trial_id, previous))
        copy = authority / f"{name}-{number}.consumed"
        _regular(copy)
        if copy.read_bytes() != receipt:
            raise ValueError("P2 local receipt mismatch")
        log = directory / _log_name(number)
        _regular(log)
        data = log.read_bytes()
        balance = _rejected_log(data, grant, number, trial_id, previous, balance)
        previous = sha256(data).hexdigest()
        seal = ledger / f"{name}-{number}.rejected.json"
        _regular(seal)
        if seal.read_bytes() != _canonical(dict(log_sha256=previous, receipt_sha256=sha256(receipt).hexdigest())):
            raise ValueError("P2 result mismatch")
        logs.add(log.name)
        local.add(copy.name)
        allowed.update((branch.name, seal.name))
    if previous != grant.previous_sha256:
        raise ValueError("P2 previous result not confirmed")
    branch = ledger / f"{previous}.next.consumed.json"
    record = _receipt(grant, registration, grant.number, grant.trial_id, previous)
    if consumed:
        allowed.add(branch.name)
        record = _read_receipt(branch, record)
    if starting or finishing:
        logs.add(_log_name(grant.number, grant))
    if finishing:
        local.add(f"{name}-{grant.number}.consumed")
    if finishing:
        copy = authority / f"{name}-{grant.number}.consumed"
        _regular(copy)
        if copy.read_bytes() != record:
            raise ValueError("P2 local receipt mismatch")
    if ({p.name for p in ledger.iterdir()} != allowed or {p.name for p in directory.iterdir()} != logs
            or {p.name for p in authority.iterdir()} != local):
        raise ValueError("unexpected P2 record")
    return branch, record, balance, scope


def seal_p2_rejection(grant):
    """Called by the trusted launcher only after clean IPC shutdown and verified non-adoption."""
    name = _batch_name(grant)
    _, record, balance, _ = _verify_scope(grant, consumed=True, finishing=True)
    directory, ledger = _p2_directory(), _ledger_directory()
    log = directory / _log_name(grant.number, grant)
    _regular(log)
    data = log.read_bytes()
    _rejected_log(data, grant, grant.number, grant.trial_id, grant.previous_sha256, balance)
    digest = sha256(data).hexdigest()
    _exclusive(ledger / f"{name}-{grant.number}.rejected.json",
               _canonical(dict(log_sha256=digest, receipt_sha256=sha256(record).hexdigest())))
    return digest


def _valid_operator(value):
    return type(value) is str and 1 <= len(value) <= 128 and value.isprintable() and bool(value.strip())


def consume_p2_approval(grant: P2Continuation, *, operator: str):
    """Trusted operator only, after verifying the independent approval and all preflight checks."""
    if not _valid_operator(operator):
        raise ValueError("invalid operator")
    path, record, _, _ = _verify_scope(grant, consumed=False)
    _exclusive(path, _canonical(dict(record, operator=operator, consumed_at=datetime.now(timezone.utc).isoformat())))
    # Only this process can continue after successful durable consumption.
    object.__setattr__(grant, "_consumed", True)


_MISSING = object()


def _usage(usage, field):
    if usage is _MISSING:
        return None, "result_unavailable"
    if usage is None:
        return None, "usage_absent"
    value = getattr(usage, field, _MISSING)
    if value is _MISSING:
        return None, "field_missing"
    if value is None:
        return None, "null"
    if type(value) is not int or value < 0:
        return None, "invalid"
    return value, "present"


def _semantic_counts(value):
    if type(value) not in (dict, MappingProxyType) or value.keys() != {"total", "counts"}:
        return None
    total, counts = value["total"], value["counts"]
    if (type(total) is not int or not 1 <= total <= 16
            or type(counts) not in (dict, MappingProxyType) or counts.keys() != set(_CODES)):
        return None
    values = {key: counts[key] for key in _CODES}
    if any(type(v) is not int or not 0 <= v <= 16 for v in values.values()) or sum(values.values()) != total:
        return None
    return {"total": total, "counts": values}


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

    @property
    def generation_method(self):
        return self._continuation.method if self._continuation is not None else None

    def prose_diagnostics(self, store_root):
        """Authorize before opening the provider, including when private capture is disabled."""
        with self._lock:
            if (self.phase != "P2" or self.generation_method != PROSE_METHOD or self.case is None
                    or not self.authorize()):
                self.stop("method_mismatch")
                raise ValueError("prose trial unavailable")
            if not self._continuation.private_diagnostics:
                return None
            try:
                from bridge.private_diagnostics import PrivateDiagnostics
                return PrivateDiagnostics(self._continuation, store_root)
            except Exception:
                self.stop("diagnostic_unavailable")
                raise ValueError("diagnostic_unavailable") from None

    def _start_p2(self):
        grant = self._continuation
        if (type(grant) is not P2Continuation or not grant._consumed
                or getattr(self._stream, "mode", None) != "x"
                or Path(self._stream.name) != _p2_directory() / _log_name(grant.number, grant)):
            raise ValueError("P2 requires an exclusive next ledger")
        object.__setattr__(grant, "_consumed", False)
        _, record, balance, self._scope = _verify_scope(grant, consumed=True, starting=True)
        _exclusive(_p2_directory().parent / "trial-authority" / f"{_batch_name(grant)}-{grant.number}.consumed", record)
        self._receipt_bytes = record
        self._opening = balance
        self.calls = balance.calls
        self.remaining = balance.remaining
        self._record("continuation", **_start_fields(grant, grant.number, grant.trial_id,
                                                      grant.previous_sha256, balance))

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
        name = f"VM-6l-{phase}.jsonl"
        if phase == "P2":
            if not continuation._consumed:
                raise ValueError("P2 approval was not consumed in this process")
            _verify_scope(continuation, consumed=True)
            name = _log_name(continuation.number, continuation)
        stream = (directory / name).open("x", encoding="utf8")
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

    def validation(self, *, trial, stage, result, category, code, reviewer, action,
                   json_diagnostic=None, semantic_diagnostic=None, reference_diagnostic=None):
        """Record only the pipeline's fixed identifiers, never the candidate or reviewer body."""
        with self._lock:
            if self._stream.closed:
                return
            if reviewer == "cancelled" and self._stop_reason in {
                "provider_error", "incomplete", "length", "refused", "content_filter", "interrupted",
            }:
                reviewer = "provider_error"
            details = {}
            if (stage, result, category, code, reviewer) == (
                    "references_assets_constraints", "fail", "references_assets_constraints",
                    "invalid_reference", None):
                reference = safe_reference(reference_diagnostic)
                if reference is not None:
                    details["reference_diagnostic"] = reference
            if semantic_diagnostic is not None:
                valid_stage = (stage, result, category, code, reviewer) == (
                    "semantic", "fail", "semantic_consistency", "semantic_inconsistency", "rejected")
                counts = _semantic_counts(semantic_diagnostic) if valid_stage else None
                if counts is None:
                    self.stop("invalid_semantic_diagnostic")
                    return
                details["semantic_diagnostic"] = counts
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

    def _batch_active(self):
        if self._continuation is None:
            return True
        try:
            _, record, opening, scope = _verify_scope(self._continuation, consumed=True, finishing=True)
            if record != self._receipt_bytes or opening != self._opening or scope != self._scope:
                return self.stop("approval_mismatch")
        except (ValueError, OSError, KeyError, TypeError, IndexError):
            return self.stop("approval_unavailable")
        return True

    def authorize(self):
        """Commit permission immediately before ask_result, after session setup."""
        with self._lock:
            if self.stopped or self._stream.closed:
                return False
            if self._cancel is not None and self._cancel.is_set():
                return self.stop("cancelled")
            return self._batch_active()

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
        if self._continuation is not None:
            if not self._batch_active():
                return None
            initial_calls = self._opening.calls if self.generation_method else _PRIOR_CALLS
            if self.calls - self._opening.calls >= 4 or self.calls - initial_calls >= self._scope["total_limit"]:
                return self.stop("call_limit")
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
                if request.method != self.generation_method:
                    return self.stop("method_mismatch")
                if request.method == PROSE_METHOD:
                    from game.scenario_generation import ScenarioGenerationRequest
                    from game.scenario_prose import prepare_prose
                    approved = prepare_prose(ScenarioGenerationRequest(request.request_id, request.case_id, {}))
                    if request != approved.llm_request():
                        return self.stop("approval_mismatch")
                options["structured_output"] = generator_options(request)
                estimate = generator_input(request.prompt, options["structured_output"], request.method)
            except (ValueError, OSError, KeyError, TypeError, RecursionError) as error:
                return self.stop("input_limit" if str(error) == "input_limit" else "invalid_schema")
        else:
            estimate = estimate_input(request.prompt)
        if estimate > _INPUT_LIMIT:
            return self.stop("input_limit")
        output = OUTPUT_LIMITS[role]
        # Reserve all three possible SDK attempts at the cache-write rate.
        reserved = 3 * (estimate * 125 + output * 500)
        if self._continuation is not None:
            initial_remaining = self._opening.remaining if self.generation_method else _PRIOR_REMAINING
            if (self._opening.remaining - self.remaining + reserved > _ADDITIONAL_LIMIT
                    or initial_remaining - self.remaining + reserved > self._scope["max_additional_nano_usd"]):
                return self.stop("budget_limit")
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
        usage = _MISSING
        try:
            if not self.authorize():
                return None
            result = ask(request, max_output_tokens=details["output_limit"], **options)
            if result is not None:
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
        input_tokens, input_status = _usage(usage, "input_tokens")
        output_tokens, output_status = _usage(usage, "output_tokens")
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
                         reason=reason, input_tokens=input_tokens, output_tokens=output_tokens,
                         input_usage_status=input_status, output_usage_status=output_status)
            if reason != "stop":
                self.stop(reason)
                return None
            return result
