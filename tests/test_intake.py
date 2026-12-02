import copy
import json
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path
from lab_school.errors import SubmissionError
from lab_school.intake import IntakeService
from lab_school.parsing import decode_json, parse_submission
from lab_school.repository import InMemoryRepository

DATA = Path(__file__).resolve().parents[1] / "data"


def sample():
    return json.loads((DATA / "submissions.jsonl").read_text(encoding="utf-8").splitlines()[0])


class IntakeTests(unittest.TestCase):
    def test_accept_duplicate_conflict_immutable(self):
        repo = InMemoryRepository()
        service = IntakeService(repo)
        raw = sample()
        original = copy.deepcopy(raw)
        first = service.accept(raw)
        self.assertEqual(first.status, "accepted")
        self.assertIs(service.accept(raw).submission, first.submission)
        self.assertEqual(service.accept(raw).status, "duplicate")
        raw["code"] += "\n# change"
        with self.assertRaises(SubmissionError) as error:
            service.accept(raw)
        self.assertEqual(error.exception.issue.code, "conflict")
        self.assertEqual(repo.all(), (first.submission,))
        self.assertEqual(first.submission.code, original["code"])
        raw["ai_declaration"]["used"] = True
        self.assertFalse(first.submission.ai_declaration.used)
        with self.assertRaises(FrozenInstanceError):
            first.submission.code = "mutate"

    def test_parser_does_not_modify_input(self):
        raw = sample()
        original = copy.deepcopy(raw)
        parse_submission(raw)
        self.assertEqual(raw, original)
        raw["extra"] = 1
        original = copy.deepcopy(raw)
        with self.assertRaises(SubmissionError):
            parse_submission(raw)
        self.assertEqual(raw, original)

    def test_schema_errors(self):
        variants = [("student_id", " "), ("student_id", 12), ("submitted_at", "yesterday"),
                    ("submitted_at", "2026-09-01T10:00:00"), ("schema_version", True),
                    ("schema_version", 2), ("code", 1), ("template_id", " "), ("extra", 1),
                    ("ai_declaration", []), ("text", None)]
        for field, value in variants:
            with self.subTest(field=field, value=value):
                raw = sample()
                raw[field] = value
                with self.assertRaises(SubmissionError) as error:
                    parse_submission(raw)
                self.assertTrue(error.exception.issue.field)
                self.assertTrue(error.exception.issue.message)
        for raw in ([], None, {}, {"schema_version": 1}):
            with self.assertRaises(SubmissionError):
                parse_submission(raw)

    def test_ai_validation(self):
        for patch in ({"used": "false"}, {"verified_by_student": 1}, {"used": True},
                      {"tool": " "}, {"extra": 1}):
            raw = sample()
            raw["ai_declaration"].update(patch)
            with self.subTest(patch=patch), self.assertRaises(SubmissionError):
                parse_submission(raw)
        raw = sample()
        raw["ai_declaration"].update(used=True, tool="ChatGPT", purpose="Разбор", verified_by_student=False)
        self.assertTrue(parse_submission(raw).ai_declaration.used)

    def test_strict_json(self):
        for raw in ('{broken', '', '{"a":1,"a":2}', '{"a":NaN}', '{"a":Infinity}'):
            with self.subTest(raw=raw), self.assertRaises(SubmissionError) as error:
                decode_json(raw)
            self.assertEqual(error.exception.issue.code, "invalid_json")

    def test_new_id_is_new_version(self):
        service = IntakeService(InMemoryRepository())
        raw = sample()
        service.accept(raw)
        raw["submission_id"] = "new-version"
        self.assertEqual(service.accept(raw).status, "accepted")

    def test_empty_content(self):
        raw = sample()
        raw.update(text=" ", code="\n")
        with self.assertRaises(SubmissionError):
            parse_submission(raw)
