"""Opt-in rejection evidence. No IPC input or game save can select the destination."""

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess

from bridge.trial_control import _exclusive, _regular
from game.scenario_prose import METHOD

# The trusted operator provisions the root with a private, inheritable ACL in advance.
_ACL = r"""
$ErrorActionPreference = 'Stop'
$p = $env:VM_DIAGNOSTIC_PATH
if ([IO.DriveInfo]::new([IO.Path]::GetPathRoot($p)).DriveType -ne 'Fixed') { throw 'drive' }
$user = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$acl = Get-Acl -LiteralPath $p
$sid = [Security.Principal.SecurityIdentifier]
if ($acl.GetOwner($sid).Value -ne $user -or !$acl.AreAccessRulesCanonical) { throw 'owner' }
$private = $false
foreach ($rule in $acl.GetAccessRules($true,$true,$sid)) {
    if ($rule.AccessControlType -ne 'Allow') { continue }
    $id = $rule.IdentityReference.Value
    if ($id -notin @($user,'S-1-5-18','S-1-5-32-544')) { throw 'acl' }
    if ($id -eq $user -and ($rule.FileSystemRights -band 'FullControl') -eq 'FullControl' -and
        (!(Test-Path -LiteralPath $p -PathType Container) -or ($rule.InheritanceFlags -band 3) -eq 3)) { $private = $true }
}
if (!$private) { throw 'access' }
"""
_SECRET = re.compile(
    r'(?i)sk-[\w-]{8,}|(?:authorization|api[_ -]?key|bearer|cookie|password|access_token|'
    r'openai_api_key|x-api-key|set-cookie)["\x27]?\s*[:= ]'
)


def _check_value(value, credential):
    if isinstance(value, str):
        value.encode("utf-8")
        if _SECRET.search(value) or (credential and credential in value):
            raise ValueError("unsafe response")
    elif isinstance(value, dict):
        for key, item in value.items():
            _check_value(key + ":", credential)
            _check_value(item, credential)
    elif isinstance(value, list):
        for item in value:
            _check_value(item, credential)


def _unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("ambiguous response")
    return obj


def _invalid_constant(_):
    raise ValueError("invalid JSON constant")


def check_response(text, credential=None):
    """Inspect both representations. Never return decoded content or report a matched value."""
    try:
        if type(text) is not str:
            raise ValueError
        _check_value(text, credential)
        decoded = json.loads(text, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
        _check_value(decoded, credential)
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise ValueError("unsafe response") from None


def _root():
    return Path(os.environ["LOCALAPPDATA"]) / "VoiceMystery" / "PrivateDiagnostics"


def _check(path, *, directory):
    _regular(path, directory=directory)
    if not directory and path.stat().st_nlink != 1:
        raise ValueError("diagnostic link")
    if os.name != "nt":
        if path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077:
            raise ValueError("diagnostic access")
        return
    system = Path(os.environ["SystemRoot"])
    exe = system / "System32/WindowsPowerShell/v1.0/powershell.exe"
    subprocess.run([str(exe), "-NoProfile", "-NonInteractive", "-Command", _ACL],
                   env={"SystemRoot": str(system), "VM_DIAGNOSTIC_PATH": str(path)},
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   check=True, timeout=15)


def _private_path(trial_id):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", trial_id):
        raise ValueError("invalid diagnostic ID")
    root = _root()
    _check(root, directory=True)
    repo = Path(__file__).resolve().parents[1]
    if (root.is_relative_to(repo) or root.is_relative_to(repo.parent / "temp")
            or root.is_relative_to(Path.home() / ".voicemystery")):
        raise ValueError("invalid diagnostic root")
    return root / trial_id


class PrivateDiagnostics:
    """One in-memory collection per authorized trial. Publish only a rejection."""

    def __init__(self, grant, store_root):
        if grant.method != METHOD or grant.private_diagnostics is not True:
            raise ValueError("diagnostics not authorized")
        self.trial_id = grant.trial_id
        self.directory = _private_path(self.trial_id)
        root = self.directory.parent
        store = store_root.resolve()
        if store.is_relative_to(root) or root.is_relative_to(store) or os.path.lexists(self.directory):
            raise ValueError("diagnostic separation")
        self.entries = []
        self.failed = False

    def capture(self, stage, request_id, raw):
        self.failed = True
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError("unsafe response") from None
        check_response(text)
        self.entries.append(dict(stage=stage, request_id=request_id, raw=text,
                                 sha256=sha256(raw).hexdigest()))
        self.failed = False

    def reject(self, request_id, stage, code, category):
        if self.failed:
            raise ValueError("incomplete diagnostic")
        if not self.entries:
            return
        created = datetime.now(timezone.utc)
        body = dict(trial_id=self.trial_id, request_id=request_id, method=METHOD,
                    skeleton_version="study-transfer-v1", stage=stage, code=code, category=category,
                    created=created.isoformat(), expires=(created + timedelta(days=7)).isoformat(),
                    entries=self.entries)
        if code in {"semantic_inconsistency", "fairness_violation", "scenario_disclosure_violation"}:
            # These codes are emitted only after the corresponding reviewer validates every finding.
            body["findings"] = json.loads(self.entries[-1]["raw"])["findings"]
        data = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
        directory = _private_path(self.trial_id)
        if directory != self.directory:
            raise ValueError("diagnostic root changed")
        directory.mkdir(mode=0o700)
        _check(directory, directory=True)
        target = directory / "rejection.json"
        # A private, newly-created directory is the only place where a partial file may be removed.
        try:
            _exclusive(target, data)
            _check(target, directory=False)
            if sha256(target.read_bytes()).digest() != sha256(data).digest():
                raise ValueError("diagnostic integrity")
        except Exception:
            if os.path.lexists(target):
                _regular(target)
                target.unlink()
            raise


def delete_rejection(trial_id, *, reviewed=False):
    """Operator-invoked cleanup, restricted to one private rejection, never a trial ledger."""
    directory = _private_path(trial_id)
    _check(directory, directory=True)
    target = directory / "rejection.json"
    _check(target, directory=False)
    if set(directory.iterdir()) != {target}:
        raise ValueError("unexpected diagnostic files")
    if reviewed is not True:
        expires = datetime.fromisoformat(json.loads(target.read_bytes())["expires"])
        if datetime.now(timezone.utc) < expires:
            raise ValueError("diagnostic retention")
    target.unlink()
    directory.rmdir()
