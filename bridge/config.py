"""Resolve Voice Mystery settings without applying them to the process."""

from dataclasses import dataclass, field
from io import StringIO
from os import environ as process_environ
from pathlib import Path
from types import MappingProxyType
from typing import Literal, Mapping

from dotenv.parser import parse_stream

__all__ = ["Configuration", "ConfigurationError", "SettingDiagnostic", "load_config"]

_APP_ROOT = Path(__file__).resolve().parent.parent
_FW_PATH = Path("vendor") / "ai-character-framework_v6.2.0"
_DEFAULT_PYTHON = Path(".venv") / "Scripts" / "python.exe"
_FRAMEWORK_PROVIDERS = {"openai": "openai", "gemini": "gemini", "xai": "grok"}
_SECRET_KEYS = (
    "OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "XAI_API_KEY",
    "ELEVENLABS_API_KEY",
    "VOICE_MASTER",
)
_DEFAULTS = {
    "VOICEMYSTERY_PROVIDER": "openai",
    "VOICEMYSTERY_MODEL": "",
    "VOICEMYSTERY_PYTHON": "",
    "VOICEMYSTERY_ALLOW_REAL_API": "0",
    "OPENAI_API_KEY": "",
    "GEMINI_API_KEY": "",
    "XAI_API_KEY": "",
    "ELEVENLABS_API_KEY": "",
    "FRAMEWORK_VOICE_OUTPUT_REAL_TTS": "0",
    "FRAMEWORK_VOICE_OUTPUT_PROVIDER": "elevenlabs",
    "FRAMEWORK_VOICE_OUTPUT_ALLOW_PROVIDER_EXECUTION": "0",
    "VOICE_MASTER": "",
    "APP_PRESET": "text_chat",
    "INPUT_LANGUAGE_CODE": "ja",
    "OUTPUT_LANGUAGE_CODE": "ja",
}

SettingSource = Literal["environment", "app_env", "fw_env", "default"]


class ConfigurationError(ValueError):
    """A configuration failure that can be shown without exposing values."""


@dataclass(frozen=True, slots=True)
class SettingDiagnostic:
    """Presence and origin of a setting, with the setting value omitted."""

    source: SettingSource
    has_value: bool


@dataclass(frozen=True, slots=True)
class Configuration:
    """Resolved settings. Use public_summary() for logging and diagnostics."""

    provider: str
    framework_provider: str
    model: str = field(repr=False)
    python_executable: Path = field(repr=False)
    app_preset: str = field(repr=False)
    input_language_code: str = field(repr=False)
    output_language_code: str = field(repr=False)
    framework_voice_output_provider: str = field(repr=False)
    allow_real_api: bool
    framework_real_tts_enabled: bool
    framework_provider_execution_allowed: bool
    _secrets: Mapping[str, str] = field(repr=False)
    _diagnostics: Mapping[str, SettingDiagnostic] = field(repr=False)
    _model_explicit: bool = field(default=False, repr=False)

    @property
    def explicit_generator_model(self) -> bool:
        """Defaulted or blank provider/model settings cannot authorize generation."""
        return (self.provider == "openai" and self.framework_provider == "openai"
                and self.model == "gpt-6-luna"
                and self._diagnostics["VOICEMYSTERY_PROVIDER"].source != "default"
                and self._model_explicit)

    @property
    def allow_real_tts(self) -> bool:
        """Whether all three configured execution gates permit real TTS."""
        return (
            self.allow_real_api
            and self.framework_real_tts_enabled
            and self.framework_provider_execution_allowed
        )

    def get_secret(self, name: str) -> str:
        """Return a named private setting for a trusted caller."""
        if name not in _SECRET_KEYS:
            raise ConfigurationError("Unknown private setting.")
        return self._secrets[name]

    def public_summary(self) -> dict[str, object]:
        """Return setting presence, sources, and execution permissions."""
        return {
            "settings": {
                name: {"source": item.source, "has_value": item.has_value}
                for name, item in self._diagnostics.items()
            },
            "allow_real_api": self.allow_real_api,
            "allow_real_tts": self.allow_real_tts,
        }


def _read_dotenv(root: Path, source: SettingSource) -> dict[str, str]:
    try:
        content = (root / ".env").read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        content = None
    if content is None:
        raise ConfigurationError(f"Cannot read {source} configuration.")

    settings = {}
    # The parser exposes malformed and bare entries and never expands variables.
    for binding in parse_stream(StringIO(content)):
        if binding.error or (binding.key is not None and binding.value is None):
            raise ConfigurationError(
                f"Invalid {source} configuration at line {binding.original.line}."
            )
        if binding.key in _DEFAULTS:
            settings[binding.key] = binding.value
    return settings


def _read_flag(values: Mapping[str, str], name: str) -> bool:
    value = values[name]
    if value not in ("0", "1"):
        raise ConfigurationError(f"{name} must be 0 or 1.")
    return value == "1"


def load_config(
    *,
    app_root: str | Path = _APP_ROOT,
    fw_root: str | Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> Configuration:
    """Read settings from explicit roots, without exporting them or invoking FW."""
    app_path = Path(app_root)
    fw_path = Path(fw_root) if fw_root is not None else app_path / _FW_PATH
    if not app_path.is_absolute() or not fw_path.is_absolute():
        raise ConfigurationError("Configuration roots must be absolute paths.")

    layers = (
        ("environment", process_environ if environ is None else environ),
        ("app_env", _read_dotenv(app_path, "app_env")),
        ("fw_env", _read_dotenv(fw_path, "fw_env")),
        ("default", _DEFAULTS),
    )
    values = {}
    diagnostics = {}
    for name in _DEFAULTS:
        for source, layer in layers:
            if name in layer:
                value = layer[name]
                if not isinstance(value, str):
                    raise ConfigurationError(f"{name} must be a string.")
                values[name] = value
                diagnostics[name] = SettingDiagnostic(source, bool(value))
                break

    provider = values["VOICEMYSTERY_PROVIDER"]
    if provider not in _FRAMEWORK_PROVIDERS:
        raise ConfigurationError("VOICEMYSTERY_PROVIDER must be openai, gemini, or xai.")
    model = values["VOICEMYSTERY_MODEL"]
    model_explicit = bool(model.strip())
    if not model_explicit:
        if provider != "openai":
            raise ConfigurationError("VOICEMYSTERY_MODEL is required for gemini and xai.")
        model = "gpt-6-luna"

    python_executable = app_path / Path(values["VOICEMYSTERY_PYTHON"] or _DEFAULT_PYTHON)
    if not python_executable.is_absolute():
        raise ConfigurationError("VOICEMYSTERY_PYTHON must resolve to an absolute path.")

    return Configuration(
        provider=provider,
        framework_provider=_FRAMEWORK_PROVIDERS[provider],
        model=model,
        python_executable=python_executable,
        app_preset=values["APP_PRESET"],
        input_language_code=values["INPUT_LANGUAGE_CODE"],
        output_language_code=values["OUTPUT_LANGUAGE_CODE"],
        framework_voice_output_provider=values["FRAMEWORK_VOICE_OUTPUT_PROVIDER"],
        allow_real_api=_read_flag(values, "VOICEMYSTERY_ALLOW_REAL_API"),
        framework_real_tts_enabled=_read_flag(values, "FRAMEWORK_VOICE_OUTPUT_REAL_TTS"),
        framework_provider_execution_allowed=_read_flag(
            values, "FRAMEWORK_VOICE_OUTPUT_ALLOW_PROVIDER_EXECUTION"
        ),
        _secrets=MappingProxyType({name: values[name] for name in _SECRET_KEYS}),
        _diagnostics=MappingProxyType(diagnostics),
        _model_explicit=model_explicit,
    )
