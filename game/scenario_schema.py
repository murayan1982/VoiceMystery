"""Decode and structurally validate Voice Mystery scenario JSON v1.0."""

from codecs import BOM_UTF8
import json
from operator import itemgetter
from pathlib import Path
import re
from typing import Callable, Hashable, NoReturn
import unicodedata

__all__ = ["DEDUCTION_FIELDS", "ScenarioSchemaError", "load_scenario", "parse_scenario"]

_MAX_BYTES = 131_072
_MAX_JSON_DEPTH = 16
_MAX_CONDITION_DEPTH = 4
_MAX_CONDITION_NODES = 32
_DISALLOWED_NUMBER = object()
DEDUCTION_FIELDS = ("actor", "method", "motive", "location")
_ERROR_MESSAGES = {
    "read_error": "Could not read the scenario file.",
    "size_limit": "Scenario data exceeds the byte limit.",
    "invalid_encoding": "Scenario data must be UTF-8 without a BOM.",
    "invalid_json": "Scenario data is not valid JSON.",
    "duplicate_key": "Scenario JSON contains a duplicate object key.",
    "unsupported_version": "Scenario schema version is not supported.",
    "invalid_structure": "Scenario structure does not match the schema.",
}

type JsonValue = str | int | bool | list[JsonValue] | dict[str, JsonValue]
type _Check = Callable[[object], None]


class ScenarioSchemaError(ValueError):
    """A scenario failure with a stable, input-free diagnostic."""

    def __init__(self, code: str) -> None:
        self.code = code
        self.json_diagnostic = None
        super().__init__(_ERROR_MESSAGES[code])


def _invalid_structure() -> NoReturn:
    raise ScenarioSchemaError("invalid_structure")


def _literal(*choices: str) -> _Check:
    def check(value: object) -> None:
        if not isinstance(value, str) or value not in choices:
            _invalid_structure()

    return check


def _integer(minimum: int, maximum: int) -> _Check:
    def check(value: object) -> None:
        if type(value) is not int or not minimum <= value <= maximum:
            _invalid_structure()

    return check


def _boolean(value: object) -> None:
    if type(value) is not bool:
        _invalid_structure()


def _text(maximum: int) -> _Check:
    def check(value: object) -> None:
        if not isinstance(value, str) or not 1 <= len(value) <= maximum or not value.strip():
            _invalid_structure()
        if any(ch != "\n" and unicodedata.category(ch) in ("Cc", "Cs") for ch in value):
            _invalid_structure()

    return check


def _identifier(pattern: str, *, prefix: str = "", maximum: int) -> _Check:
    compiled = re.compile(pattern)

    def check(value: object) -> None:
        if (
            not isinstance(value, str)
            or len(value) > maximum
            or not value.startswith(prefix)
            or compiled.fullmatch(value) is None
        ):
            _invalid_structure()

    return check


def _numbered_id(prefix: str) -> _Check:
    return _identifier(rf"{prefix}-(?!000)[0-9]{{3}}", maximum=len(prefix) + 4)


_LOWER_ID = r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*"
_CASE_ID = _numbered_id("CASE")
_FACT_ID = _numbered_id("FT")
_TESTIMONY_ID = _numbered_id("TS")
_CLUE_ID = _numbered_id("CL")
_NAME_ID = _identifier(_LOWER_ID, maximum=48)
_INTENT_ID = _identifier(_LOWER_ID, prefix="ask_", maximum=48)
_RULE_ID = _identifier(_LOWER_ID, prefix="rule_", maximum=48)
_BACKGROUND_ID = _identifier(_LOWER_ID, prefix="bg_", maximum=48)
_PORTRAIT_ID = _identifier(_LOWER_ID, prefix="portrait_", maximum=48)


def _record(fields: dict[str, _Check], *, optional: dict[str, _Check] | None = None) -> _Check:
    allowed = fields | (optional or {})

    def check(value: object) -> None:
        if not isinstance(value, dict) or not fields.keys() <= value.keys() <= allowed.keys():
            _invalid_structure()
        for name, item in value.items():
            allowed[name](item)

    return check


def _array(
    item_check: _Check,
    minimum: int,
    maximum: int,
    *,
    unique_key: Callable[..., Hashable] | None = None,
) -> _Check:
    def check(value: object) -> None:
        if not isinstance(value, list) or not minimum <= len(value) <= maximum:
            _invalid_structure()
        for item in value:
            item_check(item)
        if unique_key is not None and len({unique_key(item) for item in value}) != len(value):
            _invalid_structure()

    return check


def _references(check: _Check, minimum: int, maximum: int) -> _Check:
    return _array(check, minimum, maximum, unique_key=lambda item: item)


_DECLARATION_ID = itemgetter("id")
_CHARACTER_ARRAY = _array(
    _record(
        {
            "id": _NAME_ID,
            "name": _text(60),
            "role": _text(80),
            "interactive": _boolean,
            "personality": _text(600),
        },
        optional={"portrait_asset_id": _PORTRAIT_ID},
    ),
    1,
    3,
    unique_key=_DECLARATION_ID,
)


def _characters(value: object) -> None:
    _CHARACTER_ARRAY(value)
    interactive = [character for character in value if character["interactive"]]
    if len(interactive) != 1 or "portrait_asset_id" not in interactive[0]:
        _invalid_structure()


_CLUE = _record({
    "id": _CLUE_ID,
    "title": _text(100),
    "canonical_evidence": _text(1000),
    "fact_ids": _references(_FACT_ID, 0, 8),
    "testimony_ids": _references(_TESTIMONY_ID, 0, 8),
    "required": _boolean,
})


def _clue(value: object) -> None:
    _CLUE(value)
    if not (value["fact_ids"] or value["testimony_ids"]):
        _invalid_structure()


_INTENT_REFERENCES = _references(_INTENT_ID, 1, 8)
_CONDITION_LEAVES = {
    "initial": _record({"type": _literal("initial")}),
    "clue_discovered": _record({"type": _literal("clue_discovered"), "clue_id": _CLUE_ID}),
    "intent_matches": _record({"type": _literal("intent_matches"), "intent_ids": _INTENT_REFERENCES}),
}


def _conditions(value: object) -> None:
    pending = [(value, 1)]
    nodes = 0
    while pending:
        node, depth = pending.pop()
        nodes += 1
        if nodes > _MAX_CONDITION_NODES or depth > _MAX_CONDITION_DEPTH or not isinstance(node, dict):
            _invalid_structure()
        if node.keys() == {"all"} or node.keys() == {"any"}:
            children = next(iter(node.values()))
            if not isinstance(children, list) or not 2 <= len(children) <= 8:
                _invalid_structure()
            pending.extend((child, depth + 1) for child in children)
        else:
            kind = node.get("type")
            if not isinstance(kind, str) or kind not in _CONDITION_LEAVES:
                _invalid_structure()
            if kind == "initial" and depth != 1:
                _invalid_structure()
            _CONDITION_LEAVES[kind](node)


def _schema_version(value: object) -> None:
    if not isinstance(value, str):
        _invalid_structure()
    if value != "1.0":
        raise ScenarioSchemaError("unsupported_version")


_CANDIDATE = _record({"id": _NAME_ID, "label": _text(100), "aliases": _array(_text(100), 0, 8)})
_DEDUCTION_RULE = _record({"points": _integer(25, 25), "evidence_clue_ids": _references(_CLUE_ID, 1, 5)})
_ENDING = _record({"title": _text(100), "text": _text(1200)})
_SCENARIO = _record({
    "schema_version": _schema_version,
    "metadata": _record({
        "id": _CASE_ID, "title": _text(80), "source": _literal("fixed", "generated"),
        "genre": _literal("mystery"), "difficulty": _literal("standard"),
        "estimated_minutes": _integer(10, 15),
    }),
    "world": _record({
        "setting": _text(120), "location": _text(120), "background_asset_id": _BACKGROUND_ID,
        "incident_type": _literal("loss", "theft"), "missing_item": _text(120),
    }),
    "characters": _characters,
    "public_overview": _text(1200),
    "truth": _record({
        "actor_id": _NAME_ID, "method_id": _NAME_ID, "motive_id": _NAME_ID,
        "location_id": _NAME_ID, "summary": _text(1200),
    }),
    "facts": _array(
        _record({"id": _FACT_ID, "canonical_text": _text(800)}),
        1, 24, unique_key=_DECLARATION_ID,
    ),
    "testimonies": _array(
        _record({
            "id": _TESTIMONY_ID, "speaker_id": _NAME_ID, "canonical_text": _text(800),
            "truthfulness": _literal("true", "false", "mixed"),
            "contradicts_fact_ids": _references(_FACT_ID, 0, 8),
        }),
        0, 12, unique_key=_DECLARATION_ID,
    ),
    "clues": _array(_clue, 3, 5, unique_key=_DECLARATION_ID),
    "intents": _array(
        _record({"id": _INTENT_ID, "label": _text(80), "description": _text(240)}),
        1, 24, unique_key=_DECLARATION_ID,
    ),
    "deduction_vocabulary": _record({
        field: _array(_CANDIDATE, 1, 3, unique_key=_DECLARATION_ID)
        if field == "actor"
        else _array(_CANDIDATE, 2, 8, unique_key=_DECLARATION_ID)
        for field in DEDUCTION_FIELDS
    }),
    "disclosure_rules": _array(
        _record({"id": _RULE_ID, "target_clue_id": _CLUE_ID, "conditions": _conditions}),
        1, 20, unique_key=_DECLARATION_ID,
    ),
    "deduction_rules": _record(dict.fromkeys(DEDUCTION_FIELDS, _DEDUCTION_RULE)),
    "endings": _record(dict.fromkeys(("complete", "partial", "unresolved"), _ENDING)),
})


def _unique_object(pairs: list[tuple[str, JsonValue]]) -> dict[str, JsonValue]:
    result = {}
    for name, value in pairs:
        if name in result:
            raise ScenarioSchemaError("duplicate_key")
        result[name] = value
    return result


def _parse_integer(token: str) -> int | object:
    # Every integer in this schema is a positive two-digit number. Avoid
    # converting large tokens, but let the decoder finish checking JSON syntax.
    return int(token) if len(token) <= 2 else _DISALLOWED_NUMBER


def _reject_nonfinite(_: str) -> NoReturn:
    raise ScenarioSchemaError("invalid_json")


def _json_diagnostic(text: str, byte_count: int, error: json.JSONDecodeError | None) -> dict:
    # Never retain the decoder exception, its message, or the source document.
    kinds = {
        "Expecting value": "expected_value",
        "Expecting property name enclosed in double quotes": "expected_quoted_key",
        "Expecting ':' delimiter": "expected_colon",
        "Expecting ',' delimiter": "expected_comma",
        "Extra data": "extra_data",
        "Unterminated string starting at": "unterminated_string",
        "Invalid control character at": "control_character",
    }
    kind = "non_finite" if error is None else kinds.get(error.msg, "syntax_error")
    stripped = text.strip()
    return {
        "kind": kind, "line": error.lineno if error else None,
        "column": error.colno if error else None, "position": error.pos if error else None,
        "characters": len(text), "bytes": byte_count, "code_fence": "```" in text,
        "starts_object": stripped.startswith("{"), "ends_object": stripped.endswith("}"),
    }


def _check_json_depth(root: dict[str, JsonValue]) -> None:
    pending = [(root, 1)]
    while pending:
        current, depth = pending.pop()
        if depth > _MAX_JSON_DEPTH:
            _invalid_structure()
        children = current.values() if isinstance(current, dict) else current
        pending.extend((child, depth + 1) for child in children if isinstance(child, (dict, list)))


def parse_scenario(data: bytes) -> dict[str, JsonValue]:
    """Return a structurally validated scenario without resolving references."""
    if not isinstance(data, bytes):
        _invalid_structure()
    if len(data) > _MAX_BYTES:
        raise ScenarioSchemaError("size_limit")
    if data.startswith(BOM_UTF8):
        raise ScenarioSchemaError("invalid_encoding")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = None
    if text is None:
        raise ScenarioSchemaError("invalid_encoding")

    error = None
    try:
        value = json.loads(
            text,
            object_pairs_hook=_unique_object,
            parse_int=_parse_integer,
            parse_float=lambda _: _DISALLOWED_NUMBER,
            parse_constant=_reject_nonfinite,
        )
    except json.JSONDecodeError as exc:
        error = ScenarioSchemaError("invalid_json")
        error.json_diagnostic = _json_diagnostic(text, len(data), exc)
    except ScenarioSchemaError as exc:
        if exc.code == "invalid_json":
            exc.json_diagnostic = _json_diagnostic(text, len(data), None)
        raise
    except RecursionError:
        error = ScenarioSchemaError("invalid_structure")
    if error is not None:
        raise error

    if not isinstance(value, dict):
        _invalid_structure()
    _check_json_depth(value)
    _SCENARIO(value)
    return value


def load_scenario(path: Path) -> dict[str, JsonValue]:
    """Read at most the scenario byte limit plus one byte from a chosen path."""
    try:
        with path.open("rb", buffering=0) as stream:
            data = stream.read(_MAX_BYTES + 1)
    except (OSError, ValueError):
        data = None
    if data is None:
        raise ScenarioSchemaError("read_error")
    return parse_scenario(data)
