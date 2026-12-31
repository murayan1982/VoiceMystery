"""Run the real FW's offline public-contract smoke in an isolated worker."""

from importlib.abc import MetaPathFinder
import inspect
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
from typing import Mapping

_SCRIPT = Path(__file__).resolve()
_APP_ROOT = _SCRIPT.parent.parent
if __name__ == "__main__" and str(_APP_ROOT) not in sys.path:
    sys.path.append(str(_APP_ROOT))

from bridge.config import load_config
from bridge.framework_runtime import FrameworkRuntime, FrameworkRuntimeError

_WORKER_TIMEOUT = 20
_TEMP_PREFIX = "VoiceMystery-fw-smoke-"
_STAGES = {"setup", "dotenv", "import", "text_contract", "stt", "tts", "cleanup"}
_SDK_MODULES = {"openai", "google", "xai_sdk", "elevenlabs", "anthropic", "groq"}
_AUDIO_MODULES = {"pyaudio", "sounddevice", "speech_recognition", "winsound", "playsound"}


class _OfflineAudit(MetaPathFinder):
    """Fail on attempts to use provider SDKs, sockets, private files, or audio."""

    def __init__(self, synthetic_files: tuple[Path, ...]) -> None:
        self.synthetic_files = set(synthetic_files)
        self.synthetic_reads = 0
        self.dotenv_denied = 0
        self.network_attempts = 0
        self.sdk_import_attempts = 0
        self.audio_attempts = 0
        self.text_factory_calls = 0
        self.side_effect_attempts = 0

    def find_spec(self, fullname: str, path=None, target=None):
        top = fullname.partition(".")[0]
        if top in _SDK_MODULES:
            self.sdk_import_attempts += 1
            raise FrameworkRuntimeError("sdk_import_forbidden")
        if top in _AUDIO_MODULES:
            self.audio_attempts += 1
            raise FrameworkRuntimeError("audio_access_forbidden")
        return None

    def profile(self, frame, event, arg):
        if (
            event == "call"
            and frame.f_globals.get("__name__") == "framework.facade"
            and frame.f_code.co_name == "create_text_chat_session"
        ):
            self.text_factory_calls += 1
            raise FrameworkRuntimeError("text_factory_forbidden")

    def audit(self, event, args):
        if event.startswith(("socket.", "http.client.", "urllib.")):
            self.network_attempts += 1
            raise FrameworkRuntimeError("network_forbidden")
        if event == "open":
            self._audit_open(*args)
        if event in {"subprocess.Popen", "os.system", "os.mkdir", "os.remove", "os.rename"}:
            self.side_effect_attempts += 1
            raise FrameworkRuntimeError("side_effect_forbidden")

    def _audit_open(self, path, mode, flags):
        if isinstance(path, (str, bytes)):
            filename = Path(os.fsdecode(path))
            if filename.name.lower().startswith(".env"):
                if filename.resolve() not in self.synthetic_files:
                    self.dotenv_denied += 1
                    raise FrameworkRuntimeError("dotenv_access_forbidden")
                self.synthetic_reads += 1
            if filename.suffix.lower() in {".wav", ".mp3", ".ogg", ".flac", ".pcm"}:
                self.audio_attempts += 1
                raise FrameworkRuntimeError("audio_access_forbidden")
        if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
            self.side_effect_attempts += 1
            raise FrameworkRuntimeError("write_forbidden")


def _inputs(root: Path, *, real: bool = False):
    return load_config(
        app_root=root / "app",
        fw_root=root / "fw-settings",
        environ={
            "OUTPUT_LANGUAGE_CODE": "ja",
            "OPENAI_API_KEY": "",
            "VOICEMYSTERY_ALLOW_REAL_API": "1" if real else "0",
        },
    )


def _require(condition: bool) -> None:
    if not condition:
        raise FrameworkRuntimeError("smoke_assertion_failed")


def _must_deny(operation, code: str) -> None:
    try:
        operation()
    except FrameworkRuntimeError as error:
        _require(error.code == code)
    else:
        raise FrameworkRuntimeError("smoke_guard_did_not_reject")


def _check_text_contract(fw, runtime, off, on):
    factory = fw.create_text_chat_session
    _require(callable(factory) and "create_text_chat_session" in fw.__all__)
    parameters = inspect.signature(factory).parameters
    expected = (
        "preset", "character_name", "provider", "model",
        "project_root", "max_output_tokens", "response_mode", "structured_output",
    )
    _require(tuple(parameters) == expected)
    for name in expected[:4]:
        _require(parameters[name].kind is inspect.Parameter.POSITIONAL_OR_KEYWORD)
    for name in expected[4:]:
        _require(parameters[name].kind is inspect.Parameter.KEYWORD_ONLY)
    defaults = {
        "preset": None,
        "character_name": None,
        "provider": None,
        "model": None,
        "project_root": None,
        "max_output_tokens": None,
        "response_mode": "character",
        "structured_output": None,
    }
    for name, default in defaults.items():
        actual = parameters[name].default
        _require(actual is None if default is None else actual == default)

    methods = {
        "ask_result": ("self", "message"),
        "ask": ("self", "text"),
        "ask_stream": ("self", "text"),
        "reset": ("self",),
        "interrupt": ("self",),
        "close": ("self",),
    }
    _require("TextChatSession" in fw.__all__)
    for name, args in methods.items():
        method = getattr(fw.TextChatSession, name)
        _require(callable(method) and tuple(inspect.signature(method).parameters) == args)
    _require(runtime.text_chat_arguments(off) == {
        "preset": "text_chat", "provider": "grok", "model": "fixture-model",
        "project_root": runtime.app_root,
    })

    _must_deny(lambda: runtime.create_text_chat_session(off), "real_api_disabled")
    _must_deny(lambda: runtime.create_text_chat_session(on), "offline_execution_only")
    signature = {
        name: {"kind": parameter.kind.name, "default": parameter.default}
        for name, parameter in parameters.items()
    }
    return signature, list(methods)


def _check_stt(fw, runtime, config, project_root):
    session = runtime.create_voice_input_session(config, project_root=project_root)
    try:
        _require(not session.info.real_stt_enabled and not session.info.supports_real_stt)
        fmt = fw.VoiceInputAudioFormat.wav(sample_rate_hz=16000, channel_count=1)
        audio = fw.VoiceInputAudioSource.from_opaque_id(
            "vm-2h-fixture", audio_format=fmt, language=config.input_language_code
        )
        result = session.transcribe_audio_result(
            audio, request=fw.VoiceInputRequest(language=config.input_language_code)
        )
        _require(result.is_completed and bool(result.text))
        _require(result.public_metadata.get("adapter") == "fake")
        for key in ("audio_read", "microphone_accessed", "provider_execution_executed"):
            _require(result.public_metadata.get(key) is False)
    finally:
        session.close()
        session.close()
    _require(session.is_closed)
    return "mock_completed"


def _check_tts(fw, runtime, config, project_root):
    session = runtime.create_voice_output_session(config, project_root=project_root)
    try:
        _require(not session.info().real_tts_enabled)
        result = session.speak(fw.VoiceOutputRequest(text="VM-2h fixture"))
        _require(result.request_state in {"unavailable", "skipped"})
        _require(not result.audio_ready and not result.audio_url)
        _require(result.audio_artifact_ref is None)
    finally:
        session.close()
        session.close()
    _require(session.is_closed)
    return result.request_state


def _worker(root: Path) -> int:
    stage = "setup"
    try:
        _require(
            root.name.startswith(_TEMP_PREFIX)
            and os.environ.get("TEMP") == str(root)
            and sys.flags.isolated
            and sys.dont_write_bytecode
        )
        runtime = FrameworkRuntime()
        audit = _OfflineAudit((root / "app" / ".env", root / "fw-settings" / ".env"))
        _require(not (_SDK_MODULES | _AUDIO_MODULES).intersection(sys.modules))
        sys.meta_path.insert(0, audit)
        sys.addaudithook(audit.audit)
        sys.setprofile(audit.profile)
        threads = set(threading.enumerate())
        off = _inputs(root)
        on = _inputs(root, real=True)
        _require(not off.allow_real_api and not off.allow_real_tts and on.allow_real_tts)
        _require(audit.synthetic_reads == 4)
        audit.synthetic_files.clear()

        stage = "dotenv"
        from dotenv import load_dotenv

        _require(os.environ.get("PYTHON_DOTENV_DISABLED") == "1")
        _require(os.environ.get("OPENAI_API_KEY") == off.get_secret("OPENAI_API_KEY") == "")
        _require(os.environ.get("APP_PRESET") == off.app_preset == "text_chat")
        _require(os.environ.get("INPUT_LANGUAGE_CODE") == off.input_language_code == "ja")
        _require(os.environ.get("OUTPUT_LANGUAGE_CODE") == off.output_language_code == "ja")
        _require(not load_dotenv(override=True))
        _require(not load_dotenv(dotenv_path=root / "app" / ".env", override=True))
        _require(os.environ.get("OPENAI_API_KEY") == "" and audit.synthetic_reads == 4)

        stage = "import"
        fw = runtime.load_framework()
        from framework.version import LATEST_PUBLISHED_RELEASE, TEXT_CHAT_API_VERSION

        _require(TEXT_CHAT_API_VERSION == "4.2" and LATEST_PUBLISHED_RELEASE == "6.1.1")
        _require(len(fw.__all__) == len(set(fw.__all__)) == 127)
        stage = "text_contract"
        signature, methods = _check_text_contract(fw, runtime, off, on)

        stage = "stt"
        stt = _check_stt(fw, runtime, off, root / "app")
        stage = "tts"
        tts = _check_tts(fw, runtime, off, root / "app")

        stage = "cleanup"
        origins = runtime.verify_loaded_origins()
        remaining = len(set(threading.enumerate()) - threads)
        _require(not (_SDK_MODULES | _AUDIO_MODULES).intersection(sys.modules))
        _require(not any((
            audit.dotenv_denied, audit.network_attempts, audit.sdk_import_attempts,
            audit.audio_attempts, audit.text_factory_calls, audit.side_effect_attempts,
            remaining,
        )))
    except Exception:
        print(json.dumps({"error": stage}))
        return 1
    finally:
        sys.setprofile(None)

    print(json.dumps({
        "version": fw.__version__,
        "text_chat_api_version": TEXT_CHAT_API_VERSION,
        "framework_origin": str(Path(fw.__file__).resolve()),
        "loaded_fw_packages": origins,
        "text_arguments": list(signature),
        "text_signature": signature,
        "latest_published_release": LATEST_PUBLISHED_RELEASE,
        "public_api_count": len(fw.__all__),
        "text_methods": methods,
        "text_factory_calls": audit.text_factory_calls,
        "sdk_import_attempts": audit.sdk_import_attempts,
        "sdk_client_creations": 0,
        "network_attempts": audit.network_attempts,
        "audio_attempts": audit.audio_attempts,
        "side_effect_attempts": audit.side_effect_attempts,
        "actual_dotenv_reads": audit.dotenv_denied,
        "dotenv_disabled": True,
        "blank_preserved": True,
        "stt": stt,
        "tts": tts,
        "voice_sessions_closed_twice": True,
        "remaining_threads": remaining,
    }))
    return 0


def run_smoke(*, host: Mapping[str, str] | None = None) -> dict[str, object]:
    """Launch, wait for, and reap one worker without exposing raw diagnostics."""
    runtime = FrameworkRuntime()
    with TemporaryDirectory(prefix=_TEMP_PREFIX) as temporary:
        root = Path(temporary).resolve()
        (root / "app").mkdir()
        (root / "fw-settings").mkdir()
        (root / "app" / ".env").write_text(
            "APP_PRESET=text_chat\nOUTPUT_LANGUAGE_CODE=fixture-app\n"
            "OPENAI_API_KEY=fixture-app-value\nVOICEMYSTERY_PROVIDER=xai\n"
            "VOICEMYSTERY_MODEL=fixture-model\nFRAMEWORK_VOICE_OUTPUT_REAL_TTS=1\n"
            "FRAMEWORK_VOICE_OUTPUT_ALLOW_PROVIDER_EXECUTION=1\n",
            encoding="utf-8",
        )
        (root / "fw-settings" / ".env").write_text(
            "APP_PRESET=fixture-fw\nOUTPUT_LANGUAGE_CODE=fixture-fw\n"
            "INPUT_LANGUAGE_CODE=ja\nOPENAI_API_KEY=fixture-fw-value\n",
            encoding="utf-8",
        )
        config = _inputs(root)
        environment = runtime.worker_environment(
            config, temp_root=root, host=os.environ if host is None else host
        )
        try:
            result = subprocess.run(
                [sys.executable, "-I", "-B", str(_SCRIPT), "--worker"],
                cwd=root, env=environment, capture_output=True, timeout=_WORKER_TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            result = None  # subprocess.run kills and waits for the timed-out child.
        if result is None:
            raise FrameworkRuntimeError("smoke_worker_timeout")
        try:
            report = json.loads(result.stdout)
        except (ValueError, UnicodeError):
            report = None
        if not isinstance(report, dict):
            raise FrameworkRuntimeError("smoke_worker_output")
        if result.returncode or result.stderr:
            stage = report.get("error")
            if isinstance(stage, str) and stage in _STAGES:
                raise FrameworkRuntimeError(f"smoke_worker_{stage}")
            raise FrameworkRuntimeError("smoke_worker_failed")
        return report


if __name__ == "__main__":
    if sys.argv[1:] == ["--worker"] and sys.flags.isolated:
        sys.exit(_worker(Path.cwd()))
    try:
        print(json.dumps(run_smoke(), indent=2))
    except FrameworkRuntimeError as error:
        print(json.dumps({"error": error.code}))
        sys.exit(1)
