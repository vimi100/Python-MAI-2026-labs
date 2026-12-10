import importlib.util
import json
import sqlite3
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from lab_school.jobs.adapters import AnalysisInput, analyze_sync, make_spec
from lab_school.jobs.codec import dump_model
from lab_school.jobs.model import JobNotFound, new_job
from lab_school.jobs.sqlite_store import SCHEMA
from lab_school.models import Assignment
from lab_school.reliability.backup import copy_snapshot
from lab_school.reliability.review import ReviewRepository

from test_lab3_executor import fixture
from test_lab4_reliability import ROOT, cli


class ReviewAndMigrationTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.directory = Path(folder.name)
        self.db = self.directory / "review.sqlite"
        source, _ = fixture()
        self.submission = source.all()[0]
        self.assignment = Assignment(self.submission.assignment_id, None, ())
        self.spec = make_spec(self.submission, self.assignment, "length")

    def create_result(self):
        store = ReviewRepository(self.db)
        store.add(self.submission)
        job, _ = store.admit(self.spec, "review", 2)
        store.claim(job.job_id, "worker", 10)
        value = analyze_sync(AnalysisInput(self.spec, self.submission))
        store.settle(job.job_id, "worker", "succeeded", report=value)
        return store, value

    def test_analysis_cannot_decide_and_reviews_are_append_only(self):
        store, report = self.create_result()
        self.assertEqual(store.history(report.report_id), ())
        with self.assertRaisesRegex(ValueError, "обоснование"):
            store.decide(report.report_id, "teacher-a", "policy_violation", " \t ")
        with self.assertRaises(JobNotFound):
            store.decide("missing", "teacher-a", "no_issue", "")
        first = store.decide(report.report_id, "teacher-a", "needs_clarification", "private note", "Поясните шаг 2.")
        second = store.decide(report.report_id, "teacher-b", "policy_violation", "Ручной разбор", None)
        self.assertEqual(ReviewRepository(self.db).history(report.report_id), (first, second))
        visible = store.student_report(report.report_id, self.submission.student_id)
        self.assertEqual(visible["report"]["report_id"], report.report_id)
        self.assertEqual([row["outcome"] for row in visible["feedback"]], ["needs_clarification"])
        self.assertNotIn("private note", str(visible))
        self.assertNotIn("teacher-a", str(visible))
        with self.assertRaises(JobNotFound):
            store.student_report(report.report_id, "other-student")

    def test_real_v1_layout_migrates_existing_report_and_allows_rollback_on_error(self):
        job = new_job(self.spec, "from-lab3", 1, 2)
        report = analyze_sync(AnalysisInput(self.spec, self.submission))
        terminal = replace(job, status="succeeded", started_at=job.created_at, finished_at=job.created_at)
        with sqlite3.connect(self.db) as connection:
            for statement in SCHEMA:  # Базовая схема зафиксирована в ЛР 3.
                connection.execute(statement)
            connection.execute("PRAGMA user_version=1")
            connection.execute("INSERT INTO submissions VALUES (?,?,?)",
                               (self.submission.submission_id, self.spec.submission_hash, dump_model(self.submission)))
            connection.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?)",
                               (job.job_id, job.idempotency_key, job.submission_id, *job.fingerprint, 1,
                                "succeeded", None, dump_model(terminal)))
            connection.execute("INSERT INTO reports VALUES (?,?)", (job.job_id, "{"))
        with self.assertRaises(ValueError):
            ReviewRepository(self.db)
        with sqlite3.connect(self.db) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertIsNone(connection.execute("SELECT name FROM sqlite_master WHERE name='pipeline_jobs'").fetchone())
            connection.execute("UPDATE reports SET payload=?", (dump_model(report),))
        upgraded = ReviewRepository(self.db)
        self.assertEqual(upgraded.get_report(job.job_id), report)
        self.assertEqual(upgraded.history(report.report_id), ())
        entered = upgraded.decide(report.report_id, "teacher", "no_issue", "Проверено", "Спасибо.")
        self.assertEqual(ReviewRepository(self.db).history(report.report_id), (entered,))
        with sqlite3.connect(self.db) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 3)

    def test_snapshot_restores_reports_and_decisions_without_overwriting(self):
        store, report = self.create_result()
        original = store.decide(report.report_id, "teacher", "no_issue", "Checked", "OK")
        backup, restored = self.directory / "snapshot.sqlite", self.directory / "restored.sqlite"
        self.assertEqual(copy_snapshot(self.db, backup), 3)
        store.decide(report.report_id, "teacher-2", "needs_clarification", "Later")
        self.assertEqual(copy_snapshot(backup, restored), 3)
        self.assertEqual(ReviewRepository(restored).history(report.report_id), (original,))
        with self.assertRaises(FileExistsError):
            copy_snapshot(self.db, restored)
        corrupt = self.directory / "bad.sqlite"
        corrupt.write_text("bad content")
        destination = self.directory / "not-created.sqlite"
        with self.assertRaises(sqlite3.DatabaseError):
            copy_snapshot(corrupt, destination)
        self.assertFalse(destination.exists())

    def test_instructor_and_student_cli(self):
        store, report = self.create_result()
        def execute(*args):
            result = cli(*args)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

        saved = execute("decide", "--db", self.db, "--report-id", report.report_id,
                        "--teacher-id", "demo-teacher", "--outcome", "no_issue", "--rationale", "hidden",
                        "--feedback", "Visible")
        self.assertEqual(execute("decisions", "--db", self.db, "--report-id", report.report_id)["decisions"], [saved])
        view = execute("feedback", "--db", self.db, "--report-id", report.report_id,
                       "--student-id", self.submission.student_id)
        self.assertEqual(view["feedback"][0]["message"], "Visible")
        self.assertNotIn("hidden", str(view))
        self.assertEqual(store.get_report(store.list_jobs()[0].job_id), report)


@unittest.skipUnless(importlib.util.find_spec("reliability_plugin"), "Установите examples/reliability_plugin")
class InstalledFailurePluginTests(unittest.TestCase):
    def test_registry_contract_and_only_one_submission_fails(self):
        with TemporaryDirectory() as folder:
            db = Path(folder) / "plugin.sqlite"
            submitted = cli("submit", ROOT / "data/submissions.jsonl", "--db", db)
            self.assertEqual(submitted.returncode, 0, submitted.stderr)
            run = cli("reliable-run", "--db", db, "--run-key", "faulty", "--assignments", "data/assignments.json",
                      "--submission-id", "sub-001", "--submission-id", "sub-002", "--submission-id", "sub-003",
                      "--analyzer", "failure-demo", "--plugins", "--config", "configs/lab4-retries.toml")
            self.assertEqual(run.returncode, 1, run.stderr)
            result = json.loads(run.stdout)
            self.assertEqual((result["counts"]["succeeded"], result["counts"]["failed"], result["retries"]), (2, 1, 2))
            self.assertEqual([j["status"] for j in result["jobs"]], ["succeeded", "failed", "succeeded"])
            self.assertEqual([e["error_code"] for e in result["events"] if e["status"] == "failed"],
                             ["dependency_unavailable"] * 3)
            store = ReviewRepository(db)
            from lab_school.contracts import validate_report
            for job in store.list_jobs():
                output = store.get_report(job.job_id)
                if job.status == "succeeded":
                    validate_report(output, store.get(job.submission_id), job.spec.context)
                    self.assertEqual(output.analyzer_id, "failure-demo")
                    self.assertEqual(store.history(output.report_id), ())
