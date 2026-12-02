import json
import unittest
from dataclasses import replace
from pathlib import Path

from lab_school.parsing import parse_assignments
from lab_school.similarity.evaluation import Observation, PairLabel, Provenance, choose_threshold, measure, validate_split
from lab_school.similarity.pipeline import load_index

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data/lab2"


class EvaluationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        def read(name):
            return json.loads((DATA / name).read_text(encoding="utf-8"))

        cls.index, cls.errors = load_index(DATA / "submissions.jsonl", parse_assignments(read("assignments.json")))
        cls.provenance = [Provenance(**row) for row in read("provenance.json")]
        cls.labels = [PairLabel(**row) for row in read("pairs.json")]

    def test_fixed_corpus_and_family_separation(self):
        self.assertEqual(self.errors, [])
        validate_split(self.index, self.provenance, self.labels)
        for side in ("tune", "eval"):
            self.assertGreaterEqual(sum(p.template_only for p in self.labels if p.split == side), 5)
        self.assertGreaterEqual(len(self.index), 30)
        self.assertGreaterEqual(len(self.labels), 40)
        tune = {p.family_id for p in self.provenance if p.split == "tune"}
        evaluation = {p.family_id for p in self.provenance if p.split == "eval"}
        self.assertTrue(tune.isdisjoint(evaluation))

    def test_leakage_and_cross_split_pair_are_rejected(self):
        altered = [replace(p, split="eval") if p.submission_id == "tune-a-rename" else p for p in self.provenance]
        with self.assertRaisesRegex(ValueError, "Утечка семейства|Недопустимый предок"):
            validate_split(self.index, altered, self.labels)
        cross = PairLabel("tune-a-base", "eval-a-base", "tune", False, False)
        with self.assertRaisesRegex(ValueError, "Недопустимая пара"):
            validate_split(self.index, self.provenance, [*self.labels, cross])

    def test_roundtrip_pair_cannot_appear_twice(self):
        first = self.labels[0]
        reversed_pair = replace(first, left_id=first.right_id, right_id=first.left_id)
        with self.assertRaisesRegex(ValueError, "продублирована"):
            validate_split(self.index, self.provenance, [*self.labels, reversed_pair])

    def test_metrics_and_explicit_abstention(self):
        rows = [Observation(True, 0.9), Observation(True, 0.1), Observation(False, 0.8),
                Observation(False, 0.2), Observation(True, None), Observation(False, None)]
        result = measure(rows, 0.5)
        self.assertEqual((result.tp, result.fp, result.tn, result.fn), (1, 1, 1, 1))
        self.assertEqual((result.precision, result.recall, result.f1), (0.5, 0.5, 0.5))
        self.assertEqual(result.undefined_count, 2)
        self.assertEqual(result.undefined_rate, 1 / 3)
        self.assertEqual(result.operational_recall, 1 / 3)

    def test_tune_chooses_higher_threshold_on_tie(self):
        self.assertEqual(choose_threshold([Observation(True, 0.8), Observation(True, 0.3)]), 0.3)
        self.assertEqual(choose_threshold([Observation(True, 0.8), Observation(False, 0.3)]), 0.8)
        self.assertEqual(choose_threshold([Observation(True, 0.8), Observation(True, 0.8)]), 0.8)
        with self.assertRaises(ValueError):
            choose_threshold([Observation(True, None), Observation(False, 0.1)])
