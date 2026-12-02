import contextlib
import io
import json
import random
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from lab_school.cli import main
from lab_school.models import AIDeclaration, Assignment, Submission
from lab_school.similarity.comparison import compare_pair, eligible, jaccard, pair_score
from lab_school.similarity.features import METHODS, Span, Template, extract_features
from lab_school.similarity.pipeline import iter_features, make_index_entry, top_k
from lab_school.sources import SourceRecord

ROOT = Path(__file__).resolve().parents[1]
LAB2 = ROOT / "data/lab2"
CODE = "def solve(items):\n    sum_value = 0\n    for value in items:\n        sum_value += value * value\n    return sum_value\n"
RENAMED = "def solve(numbers):\n    total = 0\n    for item in numbers:\n        total += item * item\n    return total\n"


def entry(ident, code=CODE, *, student=None, assignment="a", template=None):
    value = Submission(1, ident, student or ident, assignment, "2026-12-02T12:00:00+03:00",
                       "Учебная работа", code, None, AIDeclaration(False, None, None, False))
    return make_index_entry(value, Template.from_text(template))


class SimilarityTests(unittest.TestCase):
    def test_exact_and_formatting(self):
        for other in (CODE, "# note\n" + CODE.replace("    ", "        ") + "\n"):
            for method in METHODS:
                report = compare_pair(entry("a"), entry("b", other), method, threshold=0.8)
                self.assertEqual(report.score, 1.0)
                self.assertTrue(report.review_required)
                self.assertTrue(report.evidence)

    def test_renaming_and_original_ast_evidence(self):
        left = entry("a", CODE)
        right = entry("b", "# first\n\n" + RENAMED)
        self.assertLess(pair_score(left, right, "token"), 1)
        report = compare_pair(left, right, "ast", limit=20)
        self.assertEqual(report.score, 1)
        for match in report.evidence:
            self.assertEqual(match.left.start_line + 2, match.right.start_line)
            self.assertEqual(match.left.end_line + 2, match.right.end_line)
            self.assertEqual(match.right.submission_id, "b")
        self.assertTrue(report.evidence)

    def test_independent_solutions(self):
        a = entry("a", "result = x + 1\n")
        b = entry("b", "raise LookupError\n")
        for method in METHODS:
            self.assertEqual(compare_pair(a, b, method).score, 0.0)

    def test_template_exclusion_version_and_provenance(self):
        common = "from typing import Iterable\n\nMAX_SIZE = 25\n"
        for method in METHODS:
            raw = compare_pair(entry("a", common + "pass\n"), entry("b", common + "None\n"), method, threshold=0.5)
            filtered = compare_pair(entry("a", common + "pass\n", template=common),
                                    entry("b", common + "None\n", template=common), method, threshold=0.5)
            self.assertGreater(raw.score, 0)
            self.assertIn(filtered.score, (0.0, None))
            self.assertFalse(filtered.review_required)
            self.assertEqual(filtered.left_template[0].start_line, 1)
            self.assertEqual(filtered.left_template[0].end_line, 3)
            self.assertNotEqual(raw.config_hash, filtered.config_hash)
            self.assertEqual(raw.report_version, filtered.report_version)
            self.assertNotEqual(raw.template_hash, filtered.template_hash)
        partial = Template.from_text(common).locate("from typing import Iterable\nMAX_SIZE = 25\n")
        self.assertEqual(partial.ranges, ())

    def test_no_windows_bridge_even_a_comment_only_template(self):
        for template in ("# allowed\n", "z = 0\n"):
            features = extract_features("left\n" + template + "right\nagain\n", Template.from_text(template))
            self.assertEqual(features.token.occurrences, {})
            self.assertEqual(features.template_ranges, (Span(2, 2),))

    def test_ast_excludes_parent_intersecting_template(self):
        source = "def solve(x):\n    y = 0\n    return x\n"
        value = extract_features(source, Template.from_text("    y = 0\n"))
        self.assertEqual(list(value.ast.occurrences.values()), [Span(3, 3)])

    def test_physical_lines_crlf_and_unicode_separator(self):
        source = "a = 'x\u2028y'\r\nb = 3\r\n"
        a, b = entry("a", source), entry("b", source)
        for method in METHODS:
            result = compare_pair(a, b, method, limit=30)
            self.assertEqual(result.score, 1)
            self.assertEqual(a.line_count, 2)
            self.assertLessEqual(max(e.left.end_line for e in result.evidence), 2)

    def test_empty_one_empty_syntax_and_unsupported(self):
        for method in METHODS:
            blank = compare_pair(entry("a", ""), entry("b", "# comment\n"), method)
            self.assertEqual(blank.status, "insufficient_data")
            self.assertIsNone(blank.score)
            self.assertEqual(compare_pair(entry("a", ""), entry("b"), method).score, 0.0)
            invalid = compare_pair(entry("a", "def solve(x)\n    pass"), entry("b"), method)
            self.assertEqual(invalid.status, "method_error")
            self.assertIn("SyntaxError", invalid.left_issue)
            self.assertIsNone(invalid.score)
        comp = entry("a", "values = [x for x in range(3)]")
        self.assertIsNotNone(pair_score(comp, entry("b"), "token"))
        self.assertIn("UnsupportedAST", compare_pair(comp, entry("b"), "ast").left_issue)

    def test_topk_eligibility_and_ties(self):
        query = entry("q", student="student")
        others = [query, entry("same", student="student"), entry("other", assignment="other"),
                  entry("z"), entry("a"), entry("score-none", "def bad(")]
        for method in METHODS:
            results = top_k(query, others, method, k=2, threshold=0.9)
            self.assertEqual([r.right_id for r in results], ["a", "z"])
        self.assertFalse(eligible(query, replace(query, student_id="another")))
        with self.assertRaises(ValueError):
            compare_pair(query, others[1], "token")

    def test_generated_jaccard_properties(self):
        rng = random.Random(20261202)
        for _ in range(300):
            a = set(rng.choices(range(27), k=rng.randrange(24)))
            b = set(rng.choices(range(27), k=rng.randrange(24)))
            score = jaccard(a, b)
            self.assertEqual(score, jaccard(b, a))
            self.assertEqual(score, len(a & b) / len(a | b) if a or b else None)
            if score is not None:
                self.assertLessEqual(0, score)
                self.assertLessEqual(score, 1)
            if a:
                self.assertEqual(jaccard(a, a), 1.0)

    def test_generated_ast_evidence_and_symmetry(self):
        rng = random.Random(123)
        for n in range(45):
            offset = rng.randrange(1, 10)
            code = CODE.replace("sum_value = 0", f"sum_value = {n}")
            equivalent = RENAMED.replace("total = 0", f"total = {n}")
            left, right = entry("a", code), entry("b", "\n" * offset + equivalent)
            for method in METHODS:
                a = compare_pair(left, right, method)
                b = compare_pair(right, left, method)
                self.assertEqual(a.score, b.score)
                if method == "ast":
                    self.assertEqual(a.score, 1)
                    self.assertTrue(a.evidence)
                    self.assertTrue(all(x.left.start_line + offset == x.right.start_line for x in a.evidence))

    def test_lazy_pipeline_duplicate_conflict_and_recovery(self):
        rows = (LAB2 / "submissions.jsonl").read_text(encoding="utf-8").splitlines()
        first, second = map(json.loads, rows[:2])
        consumed = []

        def source():
            for n, data in enumerate((first, first, dict(first, code="new"), second), 1):
                consumed.append(n)
                yield SourceRecord("test", n, data)

        result = iter_features(source(), [Assignment(first["assignment_id"], None, ())])
        self.assertEqual(consumed, [])
        self.assertEqual(next(result).submission_id, first["submission_id"])
        self.assertEqual(consumed, [1])
        issue = next(result)
        self.assertEqual((issue.line, issue.code), (3, "conflict"))
        self.assertEqual(next(result).submission_id, second["submission_id"])

    def test_cli_writes_topk_jsonl_and_does_not_overwrite_source(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "pairs.jsonl"
            argv = ["compare", str(LAB2 / "submissions.jsonl"), "--assignments", str(LAB2 / "assignments.json"),
                    "--query", "eval-a-base", "--top-k", "2", "--method", "ast"]
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main([*argv, "--output", str(out)]), 0)
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main([*argv, "--output", str(LAB2 / "submissions.jsonl")]), 2)
            rows = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(rows), 2)
            self.assertTrue(all(row["left_id"] == "eval-a-base" for row in rows))
            self.assertTrue(all(row["right_id"] != "eval-a-revision" for row in rows))
