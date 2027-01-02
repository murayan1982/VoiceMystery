"""Offline contract checks for the opt-in skeleton and prose boundary."""

from dataclasses import replace
from hashlib import sha256
import json
import unittest
from unittest.mock import patch

from bridge.provider_contract import LLMRole, ResultStatus
from game.generated_scenario_validation import GeneratedScenarioValidationError
from game.scenario_generation import ScenarioGenerationError, ScenarioGenerationRequest, ValidationCategory
from game.scenario_generation_prompt import generation_output
from game.scenario_prose import complete_prose, prepare_prose
from game.scenario_skeleton import Timeline, build_skeleton, validate_skeleton
from tests.fakes.fake_llm import FakeLLM
from tests.fakes.scripted_response import ScriptedResponse


def _request(conditions=None):
    return ScenarioGenerationRequest("prose-1", "CASE-002", conditions)


def _encode(data):
    return json.dumps(data, ensure_ascii=False, indent=2).encode("utf8")


def _response(prepared):
    # These are synthetic text values for contract tests only, not a quality assessment.
    fields = {
        "title": "標本帳の行方",
        "overview": "エレナに書斎の記録を見せてもらおう。",
        "summary": "管理人は湿気から標本帳を守るため、書類箱に入れて書斎の保管庫へ移した。",
        "person_1": "書斎の資料を丁寧に案内する。",
        "person_2": "資料の保存に気を配るが、失敗を言い出しにくい。",
        "testimony_1": "私は標本帳を持ち出していません。",
        "clue_1_title": "受領欄の署名",
        "clue_1_note": "管理人の否認と署名を照らし合わせよう。",
        "clue_2_title": "運び方の記録",
        "clue_2_note": "運搬票の記述は書類箱を使ったことを示す。",
        "clue_3_title": "作業の理由",
        "clue_3_note": "管理票は湿気対策が目的だったことを示す。",
        "clue_4_title": "最初の保管先",
        "clue_4_note": "保管票の初回欄に書斎の保管庫とある。",
        "intent_1": "持出簿に添付された運搬票を見せてもらえますか？",
        "intent_2": "運搬票が示す管理票には、どんな理由が書かれていますか？",
        "intent_3": "管理票にある保管票で、最初の保管先を確認できますか？",
        "complete_title": "記録がつながった",
        "complete_text": "四つの記録を結び、標本帳が移された経緯を解き明かした。",
        "partial_title": "残る疑問",
        "partial_text": "標本帳の移動を一部まで説明できた。記録をもう一度見直したい。",
        "unresolved_title": "手掛かりを探して",
        "unresolved_text": "標本帳の移動を説明するには、まだ手掛かりが足りなかった。",
    }
    assert fields.keys() == set(prepared.options()["schema"]["required"])
    return fields


class SkeletonTests(unittest.TestCase):
    def test_structure_conditions_and_route(self):
        for conditions in ({}, {"actor": "エレナ", "missing_item": "時計", "method": "風呂敷に包む",
                                    "motive": "修理の準備", "location": "書斎の棚"}):
            with self.subTest(conditions=conditions):
                skeleton = build_skeleton(_request(conditions))
                self.assertEqual(skeleton, build_skeleton(_request(conditions)))
                data = json.loads(skeleton.probe)
                required = {c["id"] for c in data["clues"] if c["required"]}
                for rule in data["deduction_rules"].values():
                    self.assertEqual(rule["points"], 25)
                    self.assertTrue(set(rule["evidence_clue_ids"]) <= required)
                route = validate_skeleton(skeleton)
                self.assertEqual(len(route.steps), 3)
                self.assertTrue(all(len(step.intent_ids) == 1 for step in route.steps))
                self.assertEqual(required, set(route.initial_clue_ids).union(*(step.clue_ids for step in route.steps)))
                self.assertEqual(data["testimonies"][0]["speaker_id"], data["truth"]["actor_id"])
                self.assertEqual(data["testimonies"][0]["contradicts_fact_ids"], ["FT-002"])

    def test_invalid_skeleton_is_rejected_before_request(self):
        skeleton = build_skeleton(_request())
        for field, value, code in (
            ("id", "CL-000", "invalid_structure"),
            ("id", "CL-002", "invalid_structure"),
            ("fact_ids", ["FT-999"], "invalid_reference"),
            ("required", False, "invalid_evidence"),
        ):
            with self.subTest(field=field, value=value):
                data = json.loads(skeleton.probe)
                data["clues"][0][field] = value
                with self.assertRaises(GeneratedScenarioValidationError) as caught:
                    validate_skeleton(replace(skeleton, probe=_encode(data)))
                self.assertEqual(caught.exception.code, code)
        data = json.loads(skeleton.probe)
        data["disclosure_rules"].pop()
        with self.assertRaises(GeneratedScenarioValidationError) as caught:
            validate_skeleton(replace(skeleton, probe=_encode(data)))
        self.assertEqual(caught.exception.code, "unreachable_required_clue")
        data = json.loads(skeleton.probe)
        data["truth"]["actor_id"] = "elena"
        with self.assertRaisesRegex(ScenarioGenerationError, "skeleton_mismatch"):
            validate_skeleton(replace(skeleton, probe=_encode(data)))

    def test_interval_order_and_factual_anchors(self):
        for change in ({"last_seen": 550}, {"removed": 549}, {"stored": 555}, {"stored": 571},
                       {"discovered": 570}, {"interview": 585}, {"interview": 1440}, {"removed": True}):
            with self.subTest(change=change), self.assertRaisesRegex(ScenarioGenerationError, "invalid_timeline"):
                build_skeleton(_request(), timeline=replace(Timeline(), **change))
        skeleton = build_skeleton(_request())
        with self.assertRaisesRegex(ScenarioGenerationError, "skeleton_mismatch"):
            validate_skeleton(replace(skeleton, timeline=replace(skeleton.timeline, removed=556)))


class ProseTests(unittest.TestCase):
    def setUp(self):
        self.prepared = prepare_prose(_request())
        self.fields = _response(self.prepared)

    def test_schema_is_closed_and_input_is_bounded(self):
        schema = self.prepared.options()["schema"]
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(schema["required"], list(schema["properties"]))
        self.assertEqual(len(schema["required"]), 23)
        self.assertFalse(any(name.startswith("fact_") for name in schema["required"]))
        self.assertTrue(all(v["type"] == "string" and v["minLength"] == 1 and v["maxLength"] > 0
                            for v in schema["properties"].values()))
        self.assertTrue(json.loads(self.prepared.envelope)["json_schema"]["strict"])
        self.assertEqual(self.prepared.input_estimate, 3761)
        conditions = {k: "あ" * n for k, n in (("missing_item", 120), ("actor", 60), ("method", 100),
                                               ("motive", 100), ("location", 100))}
        maximum = prepare_prose(ScenarioGenerationRequest("max", "CASE-003", conditions, tuple(ValidationCategory)))
        self.assertEqual(maximum.input_estimate, 5767)
        self.assertLessEqual(maximum.input_estimate, 8000)
        with patch("game.scenario_prose.estimate_input", return_value=8001):
            with self.assertRaisesRegex(ScenarioGenerationError, "input_limit"):
                prepare_prose(_request())
        schema["required"].clear()
        self.assertEqual(len(self.prepared.options()["schema"]["required"]), 23)

    def test_one_fake_response_preserves_both_byte_sequences(self):
        raw = b" \n" + _encode(self.fields) + b"\n"
        fake = FakeLLM({LLMRole.SCENARIO_GENERATOR: [ScriptedResponse(ResultStatus.SUCCESS, raw.decode())]})
        response = fake.generate(self.prepared.llm_request())
        original = response.value.encode()
        result = complete_prose(self.prepared, response.request_id, original)
        self.assertEqual(fake.call_count, 1)
        self.assertEqual(result.method, "skeleton-prose-v1")
        self.assertEqual(result.skeleton_version, "study-transfer-v1")
        self.assertEqual(result.request_id, response.request_id)
        self.assertIs(result.response_bytes, original)
        self.assertEqual(result.response_bytes, raw)
        self.assertEqual(result.response_sha256, sha256(raw).hexdigest())
        self.assertIs(result.candidate.raw_json, result.validated.raw_json)
        self.assertEqual(result.candidate_sha256, sha256(result.candidate.raw_json).hexdigest())
        self.assertNotEqual(result.response_sha256, result.candidate_sha256)
        data = result.validated.scenario_data()
        self.assertEqual(list(data), list(generation_output()["schema"]["properties"]))
        self.assertEqual(data["metadata"]["title"], self.fields["title"])
        self.assertTrue(data["clues"][0]["canonical_evidence"].endswith(self.fields["clue_1_note"]))
        plan = json.loads(self.prepared.skeleton.probe)
        for section in ("world", "deduction_rules", "deduction_vocabulary", "disclosure_rules"):
            self.assertEqual(data[section], plan[section])
        data["truth"]["actor_id"] = "changed"
        self.assertEqual(result.validated.scenario_data()["truth"]["actor_id"], plan["truth"]["actor_id"])

    def test_fixed_facts_cannot_be_replaced_by_prose(self):
        plan = json.loads(self.prepared.skeleton.probe)
        forged = dict(self.fields, fact_2="08:00 事件はなかった")
        with self.assertRaisesRegex(ScenarioGenerationError, "invalid_prose_fields"):
            complete_prose(self.prepared, "prose-1", _encode(forged))
        # A conflicting note must not change the fixed facts or source record.
        note = dict(self.fields, clue_1_note="08:00に持ち出したという記述")
        result = complete_prose(self.prepared, "prose-1", _encode(note))
        data = result.validated.scenario_data()
        self.assertEqual(data["facts"], plan["facts"])
        self.assertIn("09:15", data["facts"][1]["canonical_text"])
        self.assertEqual(data["clues"][0]["canonical_evidence"],
                         plan["clues"][0]["canonical_evidence"] + "\n" + note["clue_1_note"])

    def test_evidence_sources_and_question_chain(self):
        result = complete_prose(self.prepared, "prose-1", _encode(self.fields))
        data = result.validated.scenario_data()
        facts = {f["id"]: f["canonical_text"] for f in data["facts"]}
        route = result.validated.route
        self.assertEqual(route.initial_clue_ids, ("CL-001",))
        previous = data["public_overview"]
        for index, (field, source) in enumerate((("actor", "持出簿"), ("method", "運搬票"),
                                                  ("motive", "管理票"), ("location", "保管票"))):
            with self.subTest(field=field):
                clue = data["clues"][index]
                self.assertTrue(clue["required"])
                self.assertEqual(data["deduction_rules"][field]["evidence_clue_ids"], [clue["id"]])
                self.assertIn(source, previous)
                evidence = clue["canonical_evidence"]
                self.assertIn(source, evidence)
                for fact_id in clue["fact_ids"]:
                    self.assertIn(facts[fact_id], evidence)
                answer = data["truth"][field + "_id"]
                label = next(c["label"] for c in data["deduction_vocabulary"][field] if c["id"] == answer)
                self.assertIn(label, evidence)
                if index:
                    intent = data["intents"][index - 1]
                    self.assertEqual(intent["label"], source)
                    self.assertIn(source, intent["description"])
                    self.assertEqual(route.steps[index - 1].intent_ids, (intent["id"],))
                    self.assertEqual(route.steps[index - 1].clue_ids, (clue["id"],))
                previous = evidence
        self.assertEqual(data["facts"], json.loads(self.prepared.skeleton.probe)["facts"])

    def test_missing_extra_duplicate_and_invalid_fields(self):
        missing = dict(self.fields)
        del missing["title"]
        invalid = [_encode(missing), _encode(dict(self.fields, truth_id="elena")),
                   b'{"title":"a","title":"b"}', b"[]", b"\xef\xbb\xbf{}", b"\xff", b"{",
                   b" " * 131073]
        invalid.extend(_encode(dict(self.fields, title=value))
                       for value in (True, 1, None, [], {}, "", "   ", "x" * 81, "a\t", "a\r"))
        invalid.append(b'{"title":"\\ud800"}')
        for index, raw in enumerate(invalid):
            with self.subTest(index=index), self.assertRaises(ScenarioGenerationError):
                complete_prose(self.prepared, "prose-1", raw)

    def test_binding_and_contract_mismatches_are_rejected(self):
        raw = _encode(self.fields)
        with self.assertRaisesRegex(ScenarioGenerationError, "request_mismatch"):
            complete_prose(self.prepared, "another", raw)
        for change in ({"prompt": "changed"}, {"envelope": "{}"}):
            with self.assertRaisesRegex(ScenarioGenerationError, "prose_contract_mismatch"):
                complete_prose(replace(self.prepared, **change), "prose-1", raw)
        with self.assertRaises(ScenarioGenerationError):
            complete_prose(self.prepared, "prose-1", bytearray(raw))
