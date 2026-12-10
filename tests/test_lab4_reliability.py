import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from lab_school.jobs.adapters import AnalysisInput, analyze_sync, make_spec
from lab_school.jobs.model import JobConflict
from lab_school.models import Assignment
from lab_school.reliability.journal import SQLiteJournal
from lab_school.reliability.pipeline import execute_pipeline
from lab_school.reliability.policy import PermanentInputError, RetryPolicy, TemporaryDependencyError
from test_lab3_executor import fixture

ROOT = Path(__file__).resolve().parents[1]
SECRET = "test-redaction-canary-volcano"


def cli(*args):
    return subprocess.run([sys.executable, "-m", "lab_school", *map(str, args)], cwd=ROOT,
                          capture_output=True, encoding="utf-8", timeout=20)


class RetryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / "test.sqlite"
        self.store = SQLiteJournal(self.db)
        source, _ = fixture()
        self.value = source.all()[0]
        self.assignment = Assignment(self.value.assignment_id, None, ())
        self.store.add(self.value)
        self.spec = make_spec(self.value, self.assignment, "length")

    def test_jitter_backoff_and_caps(self):
        policy = RetryPolicy(max_attempts=4, base_seconds=0.1, max_seconds=0.3, jitter_ratio=0.5)
        self.assertAlmostEqual(policy.delay(1, lambda: 0.5), 0.125)
        self.assertAlmostEqual(policy.delay(2, lambda: 1), 0.3)
        self.assertAlmostEqual(policy.delay(10, lambda: 1), 0.3)
        self.assertEqual(policy.classify("timeout"), "transient")
        self.assertFalse(policy.allows_retry("timeout", 1))
        self.assertTrue(replace(policy, retry_timeouts=True).allows_retry("timeout", 1))
        self.assertEqual(policy.classify("dependency_unavailable"), "transient")
        with self.assertRaises(ValueError):
            RetryPolicy(max_attempts=0)

    def test_eventual_success_and_exhaustion_and_no_private_text(self):
        calls = 0

        def failing_then_success(job, control):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise TemporaryDependencyError(f"token={SECRET} code={self.value.code}")
            return analyze_sync(AnalysisInput(job.spec, self.value))

        policy = RetryPolicy(max_attempts=3, base_seconds=0)
        run = self.store.begin_run("transient", [(self.spec, "1.0.0")], policy, 2)
        result = execute_pipeline(self.store, run, runner=failing_then_success)
        self.assertEqual((result["counts"]["succeeded"], result["retries"]), (1, 1))
        self.assertEqual([e["error_code"] for e in result["events"]], ["dependency_unavailable", None])
        self.assertEqual(len({event["job_id"] for event in result["events"]}), 1)
        self.assertEqual(len([j for j in self.store.list_jobs() if j.status == "succeeded"]), 1)
        self.assertEqual(execute_pipeline(self.store, run, runner=failing_then_success), result)
        self.assertEqual(calls, 2)

        def unavailable(job, control):
            raise TemporaryDependencyError(SECRET)

        exhausted = self.store.begin_run("exhausted", [(self.spec, "1.0.0")], policy, 2)
        failure = execute_pipeline(self.store, exhausted, runner=unavailable)
        self.assertEqual((failure["counts"]["failed"], failure["attempts"], failure["retries"]), (1, 3, 2))
        self.assertTrue(all(x["category"] == "transient" for x in failure["events"]))
        self.assertNotIn(SECRET, json.dumps([failure, result], ensure_ascii=False))
        self.assertNotIn(self.value.code, str(result))
        self.assertNotIn(SECRET.encode(), self.db.read_bytes())

    def test_permanent_and_invalid_syntax_attempted_once(self):
        def bad(job, control):
            raise PermanentInputError(SECRET)

        run = self.store.begin_run("permanent", [(self.spec, "1.0.0")], RetryPolicy(base_seconds=0), 2)
        result = execute_pipeline(self.store, run, runner=bad)
        self.assertEqual((result["attempts"], result["retries"], result["counts"]["failed"]), (1, 0, 1))
        self.assertEqual(result["events"][0]["error_code"], "invalid_input")
        wrong = replace(self.value, submission_id="broken", code="def without_colon(x)\n   pass")
        self.store.add(wrong)
        spec = make_spec(wrong, self.assignment, "length")
        retry = self.store.begin_run("syntax", [(spec, "1.0.0")], RetryPolicy(base_seconds=0), 2)
        diagnostic = execute_pipeline(self.store, retry)
        self.assertEqual([event["category"] for event in diagnostic["events"]], ["permanent"])

    def test_withheld_retry_and_duplicate_publication(self):
        run = self.store.begin_run("stable", [(self.spec, "1.0.0")], RetryPolicy(), 2)
        self.assertEqual(self.store.begin_run("stable", [(self.spec, "1.0.0")], RetryPolicy(), 2), run)
        with self.assertRaises(JobConflict):
            self.store.begin_run("stable", [(self.spec, "1.0.0")], RetryPolicy(max_attempts=1), 2)
        logical = self.store.tasks(run)[0]
        attempt = self.store.plan_attempt(run, logical.job_id, 10)
        job, _ = self.store.admit(self.spec, attempt.worker_key, 2)
        self.store.claim(job.job_id, "worker", 100)
        self.store.settle(job.job_id, "worker", "failed", error_code="dependency_unavailable")
        self.assertTrue(self.store.reconcile(run, attempt, 10, random_value=lambda: 0.5))
        self.assertFalse(self.store.reconcile(run, attempt, 50, random_value=lambda: 1))
        self.assertIsNone(self.store.plan_attempt(run, logical.job_id, 10.11))
        new = self.store.plan_attempt(run, logical.job_id, 10.12)
        second, _ = self.store.admit(self.spec, new.worker_key, 2)
        self.store.claim(second.job_id, "worker", 100)
        report = analyze_sync(AnalysisInput(self.spec, self.value))
        self.store.settle(second.job_id, "worker", "succeeded", report=report)
        self.assertTrue(self.store.reconcile(run, new, 11))
        self.assertFalse(self.store.reconcile(run, new, 12))
        self.assertEqual(self.store.diagnostics(run)["jobs"][0]["report_id"], report.report_id)
        with sqlite3.connect(self.db) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM reports").fetchone()[0], 1)


class CrashTests(unittest.TestCase):
    def test_crash_points_and_replay_preserve_one_canonical_report(self):
        for point, expected_exit, attempts in (("before-save", 91, 2), ("after-worker-save", 92, 1),
                                               ("before-ack", 93, 1)):
            with self.subTest(point=point), tempfile.TemporaryDirectory() as folder:
                db = Path(folder) / "crash.sqlite"
                crash = subprocess.run([sys.executable, str(ROOT / "scripts/fault_lab4.py"), "--db", str(db),
                                        "--run-key", "crash", "--point", point],
                                       cwd=ROOT, capture_output=True, encoding="utf-8", timeout=12)
                self.assertEqual(crash.returncode, expected_exit, crash.stderr)
                self.assertFalse(crash.stdout)
                store = SQLiteJournal(db)
                run = store.get_run("crash")
                initial = store.diagnostics(run)
                with sqlite3.connect(db) as connection:
                    reports_before = connection.execute("SELECT COUNT(*) FROM reports").fetchone()[0]
                self.assertEqual(reports_before, 0 if point == "before-save" else 1)
                if point == "before-ack":
                    self.assertEqual(initial["counts"]["succeeded"], 1)
                recovered = cli("reliable-resume", "--db", db, "--run-key", "crash")
                self.assertEqual(recovered.returncode, 0, recovered.stderr)
                outcome = json.loads(recovered.stdout)
                self.assertEqual((outcome["counts"]["succeeded"], outcome["attempts"]), (1, attempts))
                self.assertEqual(outcome, store.diagnostics(run))
                self.assertEqual(json.loads(cli("reliable-resume", "--db", db, "--run-key", "crash").stdout), outcome)
                self.assertEqual(len([j for j in store.list_jobs() if j.status == "succeeded"]), 1)
                if point == "before-save":
                    self.assertEqual(outcome["events"][0]["error_code"], "interrupted")
                if point == "before-ack":
                    self.assertEqual(initial, outcome)
