"""Exercise real FW text-session creation and close with transport disabled."""

import argparse
from contextlib import redirect_stderr, redirect_stdout
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory

_SCRIPT = Path(__file__).resolve()
_ROOT = _SCRIPT.parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(_ROOT))

from bridge.config import load_config
from bridge.framework_runtime import FrameworkRuntime, FrameworkRuntimeError

_SDK_PERMISSION = "VOICEMYSTERY_SMOKE_ALLOW_SDK_CREATION"
_SYNTHETIC_KEY = "synthetic-for-local-construction-only"


class _Fence:
    def __init__(self):
        self.probes = 0
        self.network_attempts = 0
        self.factory_calls = 0
        self.sdk_creations = 0
        self.ask_calls = 0

    def audit(self, event, args):
        if event.startswith(("socket.", "http.client.", "urllib.")):
            self.network_attempts += 1
            raise FrameworkRuntimeError("network_forbidden")
        if event in {"subprocess.Popen", "os.system", "os.startfile", "os.spawn"}:
            raise FrameworkRuntimeError("external_process_forbidden")
        if event == "open" and isinstance(args[0], (str, bytes)):
            if Path(os.fsdecode(args[0])).name.lower().startswith(".env"):
                raise FrameworkRuntimeError("dotenv_access_forbidden")

    def profile(self, frame, event, arg):
        if event != "call":
            return
        module = frame.f_globals.get("__name__", "")
        function = frame.f_code.co_name
        if module == "framework.facade":
            if function == "create_text_chat_session":
                self.factory_calls += 1
            if function in {"ask", "ask_result", "ask_stream"}:
                self.ask_calls += 1
                raise FrameworkRuntimeError("text_request_forbidden")
        if module == "openai._client" and function == "__init__":
            if type(frame.f_locals.get("self")).__name__ == "OpenAI":
                if frame.f_locals.get("api_key") != _SYNTHETIC_KEY:
                    raise FrameworkRuntimeError("synthetic_credential_required")
                self.sdk_creations += 1

    def verify(self):
        for operation in (socket.socket, lambda: socket.getaddrinfo("localhost", 80)):
            try:
                operation()
            except FrameworkRuntimeError as error:
                if error.code == "network_forbidden":
                    self.probes += 1
        return self.probes == 2 and self.network_attempts == 2


def _worker() -> dict[str, object]:
    if not sys.flags.isolated or not sys.dont_write_bytecode or os.environ.get(_SDK_PERMISSION) != "1":
        return {"status": "NOT_RUN", "reason": "isolated_sdk_permission_required"}

    runtime = FrameworkRuntime()
    config = load_config(app_root=Path.cwd(), fw_root=Path.cwd(), environ={
        "VOICEMYSTERY_ALLOW_REAL_API": "0", "OPENAI_API_KEY": _SYNTHETIC_KEY,
    })
    if (config.allow_real_api or os.environ.get("VOICEMYSTERY_ALLOW_REAL_API") != "0"
            or any(name.endswith("_API_KEY") or name == "VOICE_MASTER" for name in os.environ)):
        return {"status": "NOT_RUN", "reason": "credential_isolation_unverified"}

    fence = _Fence()
    sys.addaudithook(fence.audit)
    if not fence.verify():
        return {"status": "NOT_RUN", "reason": "network_fence_unverified"}

    session = None
    try:
        sys.setprofile(fence.profile)
        with open(os.devnull, "w", encoding="utf-8") as sink, redirect_stdout(sink), redirect_stderr(sink):
            with runtime._text_session(config) as session:
                if session.is_closed:
                    raise FrameworkRuntimeError("text_session_not_open")
        closed = session.is_closed and session.last_close_result is not None
    finally:
        sys.setprofile(None)

    attempts = fence.network_attempts - fence.probes
    passed = closed and fence.factory_calls == 1 and fence.sdk_creations == 1 and fence.ask_calls == attempts == 0
    return {
        "status": "PASS" if passed else "FAIL",
        "sdk_creation_allowed": True,
        "live_api_allowed": False,
        "transport_fence_probes": fence.probes,
        "network_attempts_during_lifecycle": attempts,
        "factory_calls": fence.factory_calls,
        "sdk_creations": fence.sdk_creations,
        "ask_calls": fence.ask_calls,
        "closed": closed,
        "api_response": "NOT_RUN",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--allow-sdk-creation", action="store_true")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    try:
        if args.worker:
            result = _worker()
        elif not args.allow_sdk_creation:
            result = {"status": "NOT_RUN", "reason": "sdk_creation_not_authorized"}
        else:
            with TemporaryDirectory(prefix="VoiceMystery-text-smoke-") as directory:
                environment = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR") if key in os.environ}
                environment.update(TEMP=directory, TMP=directory, VOICEMYSTERY_ALLOW_REAL_API="0")
                environment[_SDK_PERMISSION] = "1"
                child = subprocess.run(
                    [sys.executable, "-I", "-B", str(_SCRIPT), "--worker"], env=environment, cwd=directory,
                    capture_output=True, timeout=20, check=False,
                )
                result = json.loads(child.stdout)
    except Exception:
        result = {"status": "FAIL", "reason": "text_lifecycle_unverified"}
    print(json.dumps(result))
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
