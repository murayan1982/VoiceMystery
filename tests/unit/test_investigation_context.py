"""Check that investigation materials are projected from direct references only."""

from copy import deepcopy
import json
import unittest

from game.clue_state import ClueState, register_clues
from game.investigation_context import project_investigation_evidence
from game.scenario_validation import parse_validated_scenario
from tests.unit.test_scenario_schema import _fact, _testimony
from tests.unit.test_scenario_validation import _valid_scenario


class InvestigationContextTests(unittest.TestCase):
    def setUp(self):
        scenario = _valid_scenario()
        scenario["facts"].extend([_fact(2), dict(_fact(3), canonical_text="非公開の矛盾先。")])
        scenario["testimonies"][0].update(truthfulness="false", contradicts_fact_ids=["FT-003"])
        scenario["testimonies"].extend([
            dict(_testimony(2), truthfulness="mixed", contradicts_fact_ids=["FT-003"]),
            dict(_testimony(3), canonical_text="許可されていない証言。"),
        ])
        scenario["clues"][1].update(fact_ids=["FT-001", "FT-002"], testimony_ids=["TS-001", "TS-002"])
        scenario["clues"][2].update(fact_ids=["FT-003"], testimony_ids=["TS-003"])
        self.scenario = parse_validated_scenario(json.dumps(scenario).encode("utf-8"))
        self.state = register_clues(self.scenario, ClueState(), ("CL-001",))

    def test_shared_material_is_only_confirmed_and_each_section_has_exact_public_fields(self):
        result = project_investigation_evidence(self.scenario, self.state, ("CL-001", "CL-002", "CL-002"))
        self.assertEqual(set(result), {"confirmed", "candidates"})
        for section, pos in (("confirmed", 0), ("candidates", 1)):
            with self.subTest(section=section):
                clue, fact, testimony = (self.scenario[key][pos] for key in ("clues", "facts", "testimonies"))
                self.assertEqual(result[section], {
                    "clues": [{key: clue[key] for key in ("id", "title", "canonical_evidence")}],
                    "facts": [{key: fact[key] for key in ("id", "canonical_text")}],
                    "testimonies": [{**{key: testimony[key] for key in ("id", "speaker_id", "canonical_text")},
                                     "speaker_name": next(person["name"] for person in self.scenario["characters"]
                                                          if person["id"] == testimony["speaker_id"])}],
                })
        wire = json.dumps(result, ensure_ascii=False)
        for forbidden in ("CL-003", "FT-003", "TS-003", "非公開の矛盾先", "許可されていない証言",
                          "truthfulness", "contradicts_fact_ids", "required", "deduction_rules"):
            self.assertNotIn(forbidden, wire)

    def test_no_candidates_and_unlinked_state_testimony_do_not_expand_materials(self):
        state = ClueState(self.state.discovered_clue_ids, frozenset({"TS-001", "TS-003"}))
        evidence = project_investigation_evidence(self.scenario, state, ())
        self.assertEqual(evidence["candidates"], {"clues": [], "facts": [], "testimonies": []})
        self.assertEqual([item["id"] for item in evidence["confirmed"]["testimonies"]], ["TS-001"])

    def test_projected_values_are_detached_from_scenario_and_state(self):
        original = deepcopy(self.scenario)
        evidence = project_investigation_evidence(self.scenario, self.state, ("CL-002", "CL-003"))
        self.assertEqual([item["id"] for item in evidence["candidates"]["clues"]], ["CL-002", "CL-003"])
        self.assertEqual([item["id"] for item in evidence["candidates"]["facts"]], ["FT-002", "FT-003"])
        evidence["confirmed"]["clues"][0]["title"] = "変更"
        evidence["confirmed"]["testimonies"].clear()
        evidence["candidates"]["facts"][0]["canonical_text"] = "変更"
        self.assertEqual(self.scenario, original)
        self.assertEqual(self.state, ClueState(frozenset({"CL-001"}), frozenset({"TS-001"})))
