"""Verify atomic, immutable clue registration on validated scenario data."""

from copy import deepcopy
from dataclasses import FrozenInstanceError
import json
import unittest

from game.clue_state import ClueState, ClueStateError, register_clues
from game.scenario_validation import parse_validated_scenario
from tests.unit.test_scenario_schema import _testimony
from tests.unit.test_scenario_validation import _valid_scenario


class ClueStateTests(unittest.TestCase):
    def setUp(self):
        scenario = _valid_scenario()
        scenario["testimonies"][0].update(truthfulness="false", contradicts_fact_ids=["FT-001"])
        scenario["testimonies"].append(dict(_testimony(2), truthfulness="mixed", contradicts_fact_ids=["FT-001"]))
        scenario["clues"][1]["testimony_ids"] = ["TS-001", "TS-002"]
        self.scenario = parse_validated_scenario(json.dumps(scenario).encode("utf-8"))

    def test_clue_state_owns_immutable_collections(self):
        clues, testimonies = {"CL-001"}, {"TS-001"}
        state = ClueState(clues, testimonies)
        clues.clear()
        testimonies.add("TS-002")
        self.assertIsInstance(state.discovered_clue_ids, frozenset)
        self.assertIsInstance(state.revealed_testimony_ids, frozenset)
        self.assertEqual(state, ClueState(frozenset({"CL-001"}), frozenset({"TS-001"})))
        with self.assertRaises(FrozenInstanceError):
            state.revealed_testimony_ids = frozenset()

    def test_same_batch_duplicates_and_shared_testimonies_are_deduplicated(self):
        current = ClueState()
        new = register_clues(self.scenario, current, ("CL-002", "CL-001", "CL-002", "CL-001"))
        self.assertEqual(new, ClueState(frozenset({"CL-001", "CL-002"}), frozenset({"TS-001", "TS-002"})))
        self.assertEqual(current, ClueState())

    def test_repeated_and_empty_batches_keep_prior_acquisitions(self):
        first = register_clues(self.scenario, ClueState(), ("CL-001",))
        next_state = register_clues(self.scenario, first, ("CL-002", "CL-001"))
        self.assertEqual(register_clues(self.scenario, next_state, ("CL-002",)), next_state)
        self.assertEqual(register_clues(self.scenario, next_state, ()), next_state)
        self.assertEqual(next_state.discovered_clue_ids, {"CL-001", "CL-002"})
        self.assertEqual(next_state.revealed_testimony_ids, {"TS-001", "TS-002"})
        self.assertEqual(first.discovered_clue_ids, {"CL-001"})
        self.assertEqual(first.revealed_testimony_ids, {"TS-001"})

    def test_unknown_and_non_clue_ids_reject_the_whole_batch(self):
        current = register_clues(self.scenario, ClueState(), ("CL-001",))
        for invalid in ("CL-999", "TS-002", ""):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ClueStateError) as raised:
                    register_clues(self.scenario, current, ("CL-002", invalid))
                self.assertEqual(raised.exception.code, "invalid_clue_id")
                self.assertEqual(str(raised.exception), "The clue registration batch contains an invalid ID.")
                self.assertEqual(current.discovered_clue_ids, {"CL-001"})
                self.assertEqual(current.revealed_testimony_ids, {"TS-001"})

    def test_invalid_id_types_reject_a_mixed_batch_without_hashing_bad_values(self):
        current = register_clues(self.scenario, ClueState(), ("CL-001",))
        for invalid in (True, 2, None, ["CL-003"], {"id": "CL-003"}):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ClueStateError) as raised:
                    register_clues(self.scenario, current, ("CL-002", invalid))
                self.assertEqual(raised.exception.code, "invalid_clue_id")
                self.assertEqual(current.discovered_clue_ids, {"CL-001"})
                self.assertEqual(current.revealed_testimony_ids, {"TS-001"})

    def test_registering_false_and_mixed_testimonies_preserves_all_scenario_data(self):
        before = deepcopy(self.scenario)
        next_state = register_clues(self.scenario, ClueState(), ("CL-002",))
        self.assertEqual(next_state.revealed_testimony_ids, {"TS-001", "TS-002"})
        self.assertEqual(self.scenario, before)
