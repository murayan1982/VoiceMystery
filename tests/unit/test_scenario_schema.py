"""VM-3a parser and structural schema checks using synthetic scenarios."""

from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

from game.scenario_schema import (
    ScenarioSchemaError,
    _check_json_depth,
    load_scenario,
    parse_scenario,
)

_BYTE_LIMIT = 131_072
_FIELDS = ("actor", "method", "motive", "location")


def _candidate(identifier):
    return {"id": identifier, "label": "分類候補", "aliases": []}


def _fact(number):
    return {"id": f"FT-{number:03d}", "canonical_text": "盆の上に布があった。"}


def _testimony(number):
    return {
        "id": f"TS-{number:03d}", "speaker_id": "keeper",
        "canonical_text": "鐘を聞きました。", "truthfulness": "true",
        "contradicts_fact_ids": [],
    }


def _clue(number):
    return {
        "id": f"CL-{number:03d}", "title": "記録", "canonical_evidence": "架空の調査記録。",
        "fact_ids": ["FT-001"], "testimony_ids": [], "required": True,
    }


def _intent(number):
    return {"id": f"ask_fixture_{number}", "label": "記録", "description": "合成の分類候補。"}


def _rule(number, condition=None):
    return {
        "id": f"rule_fixture_{number}", "target_clue_id": "CL-001",
        "conditions": {"type": "initial"} if condition is None else condition,
    }


def _scenario(source="fixed"):
    return {
        "schema_version": "1.0",
        "metadata": {
            "id": "CASE-042", "title": "消えた草笛", "source": source,
            "genre": "mystery", "difficulty": "standard", "estimated_minutes": 12,
        },
        "world": {
            "setting": "祭りの後", "location": "川辺の小屋",
            "background_asset_id": "bg_river_hut", "incident_type": "loss", "missing_item": "草笛",
        },
        "characters": [{
            "id": "keeper", "name": "見張り番", "role": "道具係", "interactive": True,
            "personality": "物静か", "portrait_asset_id": "portrait_keeper",
        }],
        "public_overview": "草笛を探す架空の調査。\n持ち主は帰宅した。",
        "truth": {
            "actor_id": "keeper", "method_id": "first", "motive_id": "first",
            "location_id": "first", "summary": "合成データの真相。",
        },
        "facts": [_fact(1)],
        "testimonies": [_testimony(1)],
        "clues": [_clue(number) for number in range(1, 4)],
        "intents": [_intent(1)],
        "deduction_vocabulary": {
            "actor": [_candidate("keeper")],
            **{field: [_candidate("first"), _candidate("second")] for field in _FIELDS[1:]},
        },
        "disclosure_rules": [_rule(1)],
        "deduction_rules": {
            field: {"points": 25, "evidence_clue_ids": ["CL-001"]} for field in _FIELDS
        },
        "endings": {
            result: {"title": "調査結果", "text": "調査を終えた。"}
            for result in ("complete", "partial", "unresolved")
        },
    }


def _encode(data):
    return json.dumps(data, ensure_ascii=False).encode("utf-8")


def _assign(data, path, value):
    for segment in path[:-1]:
        data = data[segment]
    data[path[-1]] = value


def _seen_clue():
    return {"type": "clue_discovered", "clue_id": "CL-001"}


class ScenarioSchemaTests(unittest.TestCase):
    def assert_code(self, code, data):
        with self.assertRaises(ScenarioSchemaError) as raised:
            parse_scenario(data)
        self.assertEqual(raised.exception.code, code)
        return raised.exception

    def assert_invalid(self, data):
        return self.assert_code("invalid_structure", _encode(data))

    def test_fixed_structure_loads_with_japanese(self):
        original = _scenario("fixed")
        self.assertEqual(parse_scenario(_encode(original)), original)

    def test_generated_structure_uses_the_same_schema(self):
        original = _scenario("generated")
        original["world"]["incident_type"] = "theft"
        self.assertEqual(parse_scenario(_encode(original)), original)

    def test_raw_text_and_unicode_code_points_are_preserved(self):
        original = _scenario()
        original["metadata"]["title"] = " " + "🎵" * 78 + " "
        self.assertEqual(parse_scenario(_encode(original)), original)
        original["metadata"]["title"] += " "
        self.assert_invalid(original)

    def test_load_reads_a_caller_selected_file(self):
        original = _scenario()
        with TemporaryDirectory() as directory:
            path = Path(directory) / "任意の入力.json"
            path.write_bytes(_encode(original))
            self.assertEqual(load_scenario(path), original)

    def test_file_read_errors_have_a_fixed_diagnostic(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            messages = []
            for path in (root / "fixture-private-a.json", root / "fixture-private-b.json", root):
                with self.subTest(path_type=path.suffix):
                    with self.assertRaises(ScenarioSchemaError) as raised:
                        load_scenario(path)
                    self.assertEqual(raised.exception.code, "read_error")
                    self.assertIsNone(raised.exception.__context__)
                    self.assertNotIn(str(path), str(raised.exception))
                    messages.append(str(raised.exception))
            self.assertEqual(len(set(messages)), 1)

    def test_byte_limit_includes_exact_boundary_and_rejects_plus_one(self):
        original = _scenario()
        encoded = _encode(original).ljust(_BYTE_LIMIT, b" ")
        self.assertEqual(parse_scenario(encoded), original)
        self.assert_code("size_limit", encoded + b" ")
        with TemporaryDirectory() as directory:
            path = Path(directory) / "size.json"
            path.write_bytes(encoded)
            self.assertEqual(load_scenario(path), original)
            with path.open("ab") as stream:
                stream.write(b" ")
            with self.assertRaises(ScenarioSchemaError) as raised:
                load_scenario(path)
            self.assertEqual(raised.exception.code, "size_limit")

    def test_load_requests_at_most_the_limit_plus_one_byte(self):
        stream = MagicMock()
        stream.__enter__.return_value = stream
        stream.read.return_value = b" " * (_BYTE_LIMIT + 1)
        with patch.object(Path, "open", return_value=stream):
            with self.assertRaises(ScenarioSchemaError) as raised:
                load_scenario(Path("unused.json"))
        stream.read.assert_called_once_with(_BYTE_LIMIT + 1)
        self.assertEqual(raised.exception.code, "size_limit")

    def test_invalid_utf8_and_bom_are_encoding_errors(self):
        invalid = (b'{"private_marker":"\xff"}', b"\xef\xbb\xbf" + _encode(_scenario()))
        for data in invalid:
            with self.subTest(starts_with_bom=data.startswith(b"\xef\xbb\xbf")):
                error = self.assert_code("invalid_encoding", data)
                self.assertIsNone(error.__context__)
                self.assertNotIn("private_marker", str(error))

    def test_json_diagnostic_contains_only_shape_and_location(self):
        for text, kind in (
            ('{\n"秘密":1 "x":2}', "expected_comma"),
            ('{"a":1,}', "expected_quoted_key"),
            ('{"a":"未完', "unterminated_string"),
            ('{}{}', "extra_data"),
            ('\x60\x60\x60json\n{}\n\x60\x60\x60', "expected_value"),
            ('{"a":NaN}', "non_finite"),
            ('{"a":Infinity}', "non_finite"),
            ('{"a":-Infinity}', "non_finite"),
        ):
            with self.subTest(kind=kind):
                error = self.assert_code("invalid_json", text.encode())
                diagnostic = error.json_diagnostic
                self.assertEqual(diagnostic["kind"], kind)
                self.assertEqual((diagnostic["characters"], diagnostic["bytes"]), (len(text), len(text.encode())))
                self.assertEqual(diagnostic["code_fence"], "\x60\x60\x60" in text)
                self.assertEqual(diagnostic["starts_object"], text.startswith("{"))
                self.assertEqual(diagnostic["ends_object"], text.endswith("}"))
                if kind == "non_finite":
                    self.assertIsNone(diagnostic["position"])
                    self.assertIsNone(diagnostic["line"])
                    self.assertIsNone(diagnostic["column"])
                else:
                    with self.assertRaises(json.JSONDecodeError) as parsed:
                        json.loads(text)
                    self.assertEqual((diagnostic["line"], diagnostic["column"], diagnostic["position"]),
                                     (parsed.exception.lineno, parsed.exception.colno, parsed.exception.pos))
                self.assertNotIn("秘密", repr(diagnostic))
                self.assertNotIn("未完", repr(diagnostic))
                self.assertIsNone(error.__context__)

    def test_invalid_json_errors_are_input_free(self):
        invalid = (b"", b'{"private_marker":1,}', b'["bad escape \\x"]', b"{} {}", b"/*comment*/{}")
        messages = set()
        for data in invalid:
            with self.subTest(length=len(data)):
                error = self.assert_code("invalid_json", data)
                self.assertIsNone(error.__context__)
                self.assertNotIn("private_marker", str(error))
                messages.add(str(error))
        self.assertEqual(len(messages), 1)

    def test_duplicate_keys_are_rejected_at_root_and_in_nested_objects(self):
        base = _encode(_scenario())
        root_duplicate = base.replace(b'"schema_version": "1.0"', b'"schema_version":"1.0","schema_version":"1.0"')
        nested_duplicate = base.replace(b'"source": "fixed"', b'"source": "fixed", "sourc\\u0065": "generated"')
        for data in (root_duplicate, nested_duplicate):
            with self.subTest(length=len(data)):
                self.assertIsNone(self.assert_code("duplicate_key", data).json_diagnostic)

    def test_unsupported_version_uses_its_own_code(self):
        scenario = _scenario()
        for version in ("2.0", "1.00", " 1.0", ""):
            with self.subTest(version=version):
                scenario["schema_version"] = version
                self.assert_code("unsupported_version", _encode(scenario))
        for version in (1, True, None):
            with self.subTest(version=version):
                scenario["schema_version"] = version
                self.assert_invalid(scenario)

    def test_root_must_be_an_object_with_exactly_the_required_keys(self):
        for value in (None, [], "object", 10, True):
            with self.subTest(value=value):
                self.assert_invalid(value)
        original = _scenario()
        for key in original:
            with self.subTest(missing=key):
                self.assert_invalid({k: v for k, v in original.items() if k != key})
        self.assert_invalid(original | {"notes": "not part of the contract"})

    def test_missing_and_unknown_keys_in_nested_objects(self):
        paths = (
            ("metadata", "genre"), ("world", "location"), ("characters", 0, "role"),
            ("truth", "summary"), ("facts", 0, "id"), ("testimonies", 0, "truthfulness"),
            ("clues", 0, "required"), ("intents", 0, "description"),
            ("deduction_vocabulary", "actor"), ("deduction_vocabulary", "motive", 0, "aliases"),
            ("disclosure_rules", 0, "target_clue_id"), ("deduction_rules", "actor", "points"),
            ("endings", "complete", "title"),
        )
        for path in paths:
            for extra in (False, True):
                with self.subTest(path=path, extra=extra):
                    data = _scenario()
                    parent = data
                    for key in path[:-1]:
                        parent = parent[key]
                    if extra:
                        parent["unknown"] = 10
                    else:
                        del parent[path[-1]]
                    self.assert_invalid(data)

    def test_null_floats_and_numeric_booleans_are_rejected(self):
        for value in (None, 12.0, 1.2e1, True, False, "12", [], {}):
            with self.subTest(value=value):
                data = _scenario()
                data["metadata"]["estimated_minutes"] = value
                self.assert_invalid(data)
        for token in (b"NaN", b"Infinity", b"-Infinity"):
            with self.subTest(token=token):
                raw = _encode(_scenario()).replace(b'"estimated_minutes": 12', b'"estimated_minutes": ' + token)
                self.assert_code("invalid_json", raw)
        raw = _encode(_scenario()).replace(b'"estimated_minutes": 12', b'"estimated_minutes": 1e400')
        self.assert_code("invalid_structure", raw)
        raw = _encode(_scenario()).replace(b'"estimated_minutes": 12', b'"estimated_minutes": ' + b"9" * 5000)
        self.assert_code("invalid_structure", raw)

    def test_boolean_fields_and_truthfulness_are_typed(self):
        for path in (("characters", 0, "interactive"), ("clues", 0, "required")):
            for value in (0, 1, "true", None):
                with self.subTest(path=path, value=value):
                    data = _scenario()
                    _assign(data, path, value)
                    self.assert_invalid(data)
        data = _scenario()
        data["testimonies"][0]["truthfulness"] = False
        self.assert_invalid(data)
        for value in ("true", "false", "mixed"):
            data["testimonies"][0]["truthfulness"] = value
            self.assertEqual(parse_scenario(_encode(data)), data)

    def test_integer_boundaries_and_enums(self):
        for value in (9, 10, 15, 16):
            with self.subTest(value=value):
                data = _scenario()
                data["metadata"]["estimated_minutes"] = value
                if value in (10, 15):
                    self.assertEqual(parse_scenario(_encode(data)), data)
                else:
                    self.assert_invalid(data)
        for path, value in (
            (("metadata", "source"), "Fixed"), (("metadata", "genre"), "adventure"),
            (("metadata", "difficulty"), "easy"), (("world", "incident_type"), "other"),
        ):
            with self.subTest(path=path):
                data = _scenario()
                _assign(data, path, value)
                self.assert_invalid(data)

    def test_every_text_field_honors_its_character_limit(self):
        fields = (
            (("metadata", "title"), 80), (("world", "setting"), 120),
            (("world", "location"), 120), (("world", "missing_item"), 120),
            (("characters", 0, "name"), 60), (("characters", 0, "role"), 80),
            (("characters", 0, "personality"), 600), (("public_overview",), 1200),
            (("truth", "summary"), 1200), (("facts", 0, "canonical_text"), 800),
            (("testimonies", 0, "canonical_text"), 800), (("clues", 0, "title"), 100),
            (("clues", 0, "canonical_evidence"), 1000), (("intents", 0, "label"), 80),
            (("intents", 0, "description"), 240), (("deduction_vocabulary", "actor", 0, "label"), 100),
            (("deduction_vocabulary", "actor", 0, "aliases", 0), 100),
            (("endings", "complete", "title"), 100), (("endings", "partial", "text"), 1200),
        )
        for path, limit in fields:
            for length in (0, 1, limit, limit + 1):
                with self.subTest(path=path, length=length):
                    data = _scenario()
                    if "aliases" in path:
                        data["deduction_vocabulary"]["actor"][0]["aliases"] = [""]
                    _assign(data, path, "字" * length)
                    if 1 <= length <= limit:
                        self.assertEqual(parse_scenario(_encode(data)), data)
                    else:
                        self.assert_invalid(data)

    def test_whitespace_control_and_surrogate_handling(self):
        for text in (" \n　", "A\rB", "A\tB", "A\x00B", "A\x7fB", "A\x85B", "A\ud800", "\udfffB"):
            with self.subTest(text=repr(text)):
                data = _scenario()
                data["public_overview"] = text
                self.assert_code("invalid_structure", json.dumps(data, ensure_ascii=True).encode())
        data = _scenario()
        data["public_overview"] = " A\nB "
        self.assertEqual(parse_scenario(_encode(data)), data)

    def test_numbered_ids_have_exact_ascii_format_and_exclude_zero(self):
        for field, prefix in (
            (("metadata", "id"), "CASE"), (("facts", 0, "id"), "FT"),
            (("testimonies", 0, "id"), "TS"), (("clues", 0, "id"), "CL"),
        ):
            for tail in ("001", "999", "000", "01", "0001", "００１", "001\n"):
                with self.subTest(prefix=prefix, tail=tail):
                    data = _scenario()
                    _assign(data, field, f"{prefix}-{tail}")
                    if tail in ("001", "999"):
                        self.assertEqual(parse_scenario(_encode(data)), data)
                    else:
                        self.assert_invalid(data)

    def test_lowercase_id_format_and_prefixes_count_towards_maximum(self):
        for path, prefix in (
            (("characters", 0, "id"), ""), (("truth", "method_id"), ""),
            (("intents", 0, "id"), "ask_"), (("disclosure_rules", 0, "id"), "rule_"),
            (("world", "background_asset_id"), "bg_"),
            (("characters", 0, "portrait_asset_id"), "portrait_"),
        ):
            valid = (prefix + "a", prefix + "a" * (48 - len(prefix)))
            invalid = (valid[1] + "a", prefix + "A", prefix + "a__b", prefix + "a_", prefix + "a\n")
            if prefix:
                invalid += ("a", prefix)
            for identifier in (*valid, *invalid):
                with self.subTest(path=path, identifier=identifier):
                    data = _scenario()
                    _assign(data, path, identifier)
                    if identifier in valid:
                        self.assertEqual(parse_scenario(_encode(data)), data)
                    else:
                        self.assert_invalid(data)

    def test_assets_reject_paths_urls_drives_traversal_and_extensions(self):
        for path, prefix in (
            (("world", "background_asset_id"), "bg_"),
            (("characters", 0, "portrait_asset_id"), "portrait_"),
        ):
            for value in (
                f"{prefix}a.png", f"{prefix}../a", "https://example.invalid/a",
                "C:\\fixture\\a", "../a", "/fixture/a", f"{prefix}a/b", f"{prefix}a\\b",
            ):
                with self.subTest(path=path, value=value):
                    data = _scenario()
                    _assign(data, path, value)
                    self.assert_invalid(data)

    def test_all_main_collection_size_boundaries(self):
        def character(number):
            value = deepcopy(_scenario()["characters"][0])
            value.update(id=f"person_{number}", interactive=number == 1)
            return value

        for field, minimum, maximum, factory in (
            ("characters", 1, 3, character), ("facts", 1, 24, _fact),
            ("testimonies", 0, 12, _testimony), ("clues", 3, 5, _clue),
            ("intents", 1, 24, _intent), ("disclosure_rules", 1, 20, _rule),
        ):
            for count in {max(0, minimum - 1), minimum, maximum, maximum + 1}:
                with self.subTest(field=field, count=count):
                    data = _scenario()
                    data[field] = [factory(index) for index in range(1, count + 1)]
                    if minimum <= count <= maximum:
                        self.assertEqual(parse_scenario(_encode(data)), data)
                    else:
                        self.assert_invalid(data)

    def test_duplicate_declarations_are_rejected_within_collections(self):
        for field in ("characters", "facts", "testimonies", "clues", "intents", "disclosure_rules"):
            with self.subTest(field=field):
                data = _scenario()
                duplicate = deepcopy(data[field][0])
                if field == "characters":
                    duplicate["interactive"] = False
                data[field].append(duplicate)
                self.assert_invalid(data)
        for field in _FIELDS:
            with self.subTest(vocabulary=field):
                data = _scenario()
                data["deduction_vocabulary"][field].append(
                    deepcopy(data["deduction_vocabulary"][field][0])
                )
                self.assert_invalid(data)

    def test_exactly_one_interactive_character_requires_portrait(self):
        data = _scenario()
        other = deepcopy(data["characters"][0])
        other.update(id="helper", interactive=False)
        del other["portrait_asset_id"]
        data["characters"].append(other)
        self.assertEqual(parse_scenario(_encode(data)), data)
        for states in ((False, False), (True, True), (False, True)):
            with self.subTest(states=states):
                for character, interactive in zip(data["characters"], states):
                    character["interactive"] = interactive
                self.assert_invalid(data)

    def test_reference_array_limits_and_uniqueness(self):
        paths = (
            (("testimonies", 0, "contradicts_fact_ids"), "FT", 0, 8),
            (("clues", 0, "fact_ids"), "FT", 0, 8),
            (("clues", 0, "testimony_ids"), "TS", 0, 8),
            (("deduction_rules", "location", "evidence_clue_ids"), "CL", 1, 5),
        )
        for path, prefix, minimum, maximum in paths:
            for count in {0, minimum, maximum, maximum + 1}:
                with self.subTest(path=path, count=count):
                    data = _scenario()
                    data["clues"][0]["testimony_ids"] = ["TS-001"]
                    ids = [f"{prefix}-{i:03d}" for i in range(1, count + 1)]
                    _assign(data, path, ids)
                    if minimum <= count <= maximum:
                        self.assertEqual(parse_scenario(_encode(data)), data)
                    else:
                        self.assert_invalid(data)
            data = _scenario()
            _assign(data, path, [f"{prefix}-001"] * 2)
            self.assert_invalid(data)
        data = _scenario()
        data["clues"][0]["fact_ids"] = []
        self.assert_invalid(data)

    def test_candidate_and_alias_array_limits_and_id_reuse(self):
        for field in _FIELDS:
            minimum, maximum = (1, 3) if field == "actor" else (2, 8)
            for count in (minimum - 1, minimum, maximum, maximum + 1):
                with self.subTest(field=field, count=count):
                    data = _scenario()
                    data["deduction_vocabulary"][field] = [_candidate(f"option_{i}") for i in range(count)]
                    if minimum <= count <= maximum:
                        self.assertEqual(parse_scenario(_encode(data)), data)
                    else:
                        self.assert_invalid(data)
        data = _scenario()
        data["deduction_vocabulary"]["method"][0]["aliases"] = ["別名"] * 8
        self.assertEqual(parse_scenario(_encode(data)), data)
        data["deduction_vocabulary"]["method"][0]["aliases"].append("上限外")
        self.assert_invalid(data)

    def test_all_condition_forms(self):
        intention = {"type": "intent_matches", "intent_ids": ["ask_fixture_1"]}
        for node in ({"type": "initial"}, _seen_clue(), intention, {"all": [_seen_clue(), intention]},
                     {"any": [_seen_clue(), intention]}):
            with self.subTest(node=node):
                data = _scenario()
                data["disclosure_rules"][0]["conditions"] = node
                self.assertEqual(parse_scenario(_encode(data)), data)

    def test_invalid_condition_forms_and_child_counts(self):
        invalid = (
            {"type": "unexpected"}, {"type": []}, {"type": "initial", "extra": True},
            {"type": "clue_discovered"}, {"type": "clue_discovered", "clue_id": "CL-000"},
            {"type": "intent_matches", "intent_ids": ["ask_fixture_1"], "extra": False},
            {"all": [_seen_clue(), _seen_clue()], "any": [_seen_clue(), _seen_clue()]},
            {"all": [{"type": "initial"}, _seen_clue()]}, {"any": "bad"}, [],
        )
        for node in invalid:
            with self.subTest(node=node):
                data = _scenario()
                data["disclosure_rules"][0]["conditions"] = node
                self.assert_invalid(data)
        for kind in ("all", "any"):
            for count in (0, 1, 2, 8, 9):
                with self.subTest(kind=kind, count=count):
                    data = _scenario()
                    data["disclosure_rules"][0]["conditions"] = {kind: [_seen_clue() for _ in range(count)]}
                    if count in (2, 8):
                        self.assertEqual(parse_scenario(_encode(data)), data)
                    else:
                        self.assert_invalid(data)

    def test_intent_condition_reference_limits_and_duplicates(self):
        for count in (0, 1, 8, 9):
            with self.subTest(count=count):
                data = _scenario()
                data["disclosure_rules"][0]["conditions"] = {
                    "type": "intent_matches", "intent_ids": [f"ask_fixture_{i}" for i in range(count)],
                }
                if count in (1, 8):
                    self.assertEqual(parse_scenario(_encode(data)), data)
                else:
                    self.assert_invalid(data)
        data = _scenario()
        for ids in (["ask_fixture_1", "ask_fixture_1"], ["fixture_1"]):
            data["disclosure_rules"][0]["conditions"] = {"type": "intent_matches", "intent_ids": ids}
            self.assert_invalid(data)

    def test_condition_tree_depth_four_passes_and_five_fails(self):
        tree = _seen_clue()
        data = _scenario()
        for _ in range(3):
            tree = {"all": [_seen_clue(), tree]}
        data["disclosure_rules"][0]["conditions"] = tree
        self.assertEqual(parse_scenario(_encode(data)), data)
        data["disclosure_rules"][0]["conditions"] = {"any": [_seen_clue(), tree]}
        self.assert_invalid(data)

    def test_condition_node_budget_is_per_rule(self):
        branches = [{"all": [_seen_clue() for _ in range(count)]} for count in (8, 8, 8, 3)]
        tree = {"any": branches}  # 1 root + 4 branches + 27 leaves
        data = _scenario()
        data["disclosure_rules"] = [_rule(1, tree), _rule(2, deepcopy(tree))]
        self.assertEqual(parse_scenario(_encode(data)), data)
        branches[-1]["all"].append(_seen_clue())
        self.assert_invalid(data)

    def test_json_container_depth_boundary_and_extreme_nesting(self):
        # The legal condition grammar never needs all 16 JSON levels. Test the
        # independent container budget directly at its exact boundary.
        cursor = "leaf"
        for i in range(15):
            cursor = {"child": cursor} if i % 2 == 0 else [cursor]
        root = {"child": cursor}
        _check_json_depth(root)
        with self.assertRaisesRegex(ScenarioSchemaError, "structure"):
            _check_json_depth({"child": root})
        deep = b'{"child":' + b"[" * 3000 + b'""' + b"]" * 3000 + b"}"
        self.assert_code("invalid_structure", deep)

    def test_points_and_ending_keys_are_fixed(self):
        for field in _FIELDS:
            for points in (24, 26, True, 25.0, "25"):
                with self.subTest(field=field, points=points):
                    data = _scenario()
                    data["deduction_rules"][field]["points"] = points
                    self.assert_invalid(data)
        data = _scenario()
        data["endings"]["complete"]["score"] = 100
        self.assert_invalid(data)
        data = _scenario()
        del data["endings"]["unresolved"]
        self.assert_invalid(data)

    def test_well_formed_unresolved_references_remain_for_vm_3c(self):
        data = _scenario()
        data["truth"].update(actor_id="unknown_person", method_id="unknown_candidate")
        data["world"]["background_asset_id"] = "bg_unregistered"
        data["characters"][0]["portrait_asset_id"] = "portrait_unregistered"
        data["testimonies"][0].update(speaker_id="other_person", contradicts_fact_ids=["FT-999"])
        data["clues"][0].update(fact_ids=["FT-999"], testimony_ids=["TS-999"])
        data["deduction_vocabulary"]["actor"][0]["id"] = "other_person"
        data["disclosure_rules"][0].update(
            target_clue_id="CL-999",
            conditions={"all": [
                {"type": "clue_discovered", "clue_id": "CL-999"},
                {"type": "intent_matches", "intent_ids": ["ask_unregistered"]},
            ]},
        )
        data["deduction_rules"]["location"]["evidence_clue_ids"] = ["CL-999"]
        self.assertEqual(parse_scenario(_encode(data)), data)
        data["clues"][0]["fact_ids"] = ["TS-999"]
        self.assert_invalid(data)
