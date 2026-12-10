import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Barrier, Event
from time import time

from lab_school.errors import AnalysisFailure, SubmissionError
from lab_school.jobs.adapters import AnalysisInput, analyze_sync, make_spec
from lab_school.jobs.model import JobConflict, LostClaim
from lab_school.jobs.repository import MemoryJobRepository
from lab_school.jobs.sqlite_store import SQLiteJobRepository
from lab_school.models import Assignment

from test_lab3_executor import fixture

ROOT = Path(__file__).resolve().parents[1]


def model(store):
    memory, _ = fixture()
    submission = memory.all()[0]
    store.add(submission)
    spec = make_spec(submission, Assignment(submission.assignment_id, None, ()), "length")
    return submission, spec


def cli(*args):
    return subprocess.run([sys.executable, "-m", "lab_school", *map(str, args)],
                          cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=15)


class RepositoryContractTests(unittest.TestCase):
    def test_same_repository_contract(self):
        for kind in ("memory", "sqlite"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as directory:
                db = Path(directory) / "test.sqlite"
                store = MemoryJobRepository() if kind == "memory" else SQLiteJobRepository(db)
                submission, spec = model(store)
                store.add(submission)
                with self.assertRaises(SubmissionError):
                    store.add(replace(submission, code="different"))
                self.assertEqual(store.all(), (submission,))
                job, created = store.admit(spec, "same", 2)
                self.assertTrue(created)
                again, created = store.admit(spec, "same", 44)
                self.assertFalse(created)
                self.assertEqual(job, again)
                other = replace(spec, config_version="different")
                with self.assertRaises(JobConflict):
                    store.admit(other, "same", 2)
                with self.assertRaises(JobConflict):
                    store.admit(replace(spec, submission_hash="wrong"), "same", 2)
                with self.assertRaises(JobConflict):
                    store.admit(replace(spec, analyzer_id="template"), "same", 2)
                running = store.claim(job.job_id, "worker", time() + 10)
                self.assertEqual(running.status, "running")
                self.assertIsNotNone(running.started_at)
                with self.assertRaises(LostClaim):
                    store.claim(job.job_id, "intruder", time() + 10)
                failed = store.settle(job.job_id, "worker", "failed", error_code="analysis_error")
                self.assertEqual(failed.status, "failed")
                self.assertIsNone(store.get_report(job.job_id))
                self.assertEqual(store.admit(spec, "same", 2), (failed, False))
                second, _ = store.admit(spec, "retry", 2)
                self.assertEqual(second.attempt_no, 2)
                store.claim(second.job_id, "worker", time() + 10)
                report = analyze_sync(AnalysisInput(spec, submission))
                with self.assertRaises(AnalysisFailure):
                    store.settle(second.job_id, "worker", "succeeded", report=replace(report, config_hash="bad"))
                self.assertEqual(store.get_job(second.job_id).status, "running")
                self.assertIsNone(store.get_report(second.job_id))
                result = store.settle(second.job_id, "worker", "succeeded", report=report)
                self.assertIsNotNone(result.finished_at)
                if kind == "sqlite":
                    store = SQLiteJobRepository(db)
                self.assertEqual(store.get_report(second.job_id), report)
                self.assertEqual(store.get_job(second.job_id), result)
                self.assertEqual(store.get(submission.submission_id), submission)

    def test_cancel_wins_over_concurrent_success(self):
        for kind in ("memory", "sqlite"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as directory:
                store = (MemoryJobRepository() if kind == "memory"
                         else SQLiteJobRepository(Path(directory) / "test.sqlite"))
                submission, spec = model(store)
                pending, _ = store.admit(spec, "pending", 2)
                self.assertEqual(store.request_cancel(pending.job_id).status, "cancelled")
                with self.assertRaises(LostClaim):
                    store.claim(pending.job_id, "worker", time() + 10)
                job, _ = store.admit(spec, "running", 2)
                store.claim(job.job_id, "worker", time() + 10)
                self.assertTrue(store.request_cancel(job.job_id).cancel_requested)
                report = analyze_sync(AnalysisInput(spec, submission))
                result = store.settle(job.job_id, "worker", "succeeded", report=report)
                self.assertEqual(result.status, "cancelled")
                self.assertIsNone(store.get_report(job.job_id))


class SQLiteIntegrationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / "lab3.sqlite"
        self.store = SQLiteJobRepository(self.db)
        self.submission, self.spec = model(self.store)

    def test_rollback_after_report_insert(self):
        pending, _ = self.store.admit(self.spec, "rollback", 2)
        self.store.claim(pending.job_id, "worker", time() + 10)
        report = analyze_sync(AnalysisInput(self.spec, self.submission))
        with sqlite3.connect(self.db) as connection:
            connection.executescript("""
                CREATE TRIGGER reject_success BEFORE UPDATE ON jobs
                WHEN NEW.status = 'succeeded' AND EXISTS (SELECT 1 FROM reports WHERE job_id = NEW.id)
                BEGIN SELECT RAISE(ABORT, 'after report insert'); END;
            """)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "after report insert"):
            self.store.settle(pending.job_id, "worker", "succeeded", report=report)
        reopened = SQLiteJobRepository(self.db)
        self.assertEqual(reopened.get_job(pending.job_id).status, "running")
        self.assertIsNone(reopened.get_report(pending.job_id))
        self.assertEqual(reopened.get(self.submission.submission_id), self.submission)
        with sqlite3.connect(self.db) as connection:
            connection.execute("DROP TRIGGER reject_success")
        reopened.settle(pending.job_id, "worker", "succeeded", report=report)
        self.assertEqual(reopened.get_report(pending.job_id), report)

    def test_sqlite_busy_retry_then_success_and_exhaustion(self):
        blocked, unlock = Event(), Event()
        calls = []

        def observed(attempt):
            calls.append(attempt)
            blocked.set()
            if not unlock.wait(2):
                raise AssertionError("Тест не освободил блокировку")

        other = SQLiteJobRepository(self.db, retries=2, retry_base_s=0.005, on_busy=observed)
        retry_log = []
        exhausted = SQLiteJobRepository(self.db, retries=2, retry_base_s=0.005, on_busy=retry_log.append)
        lock = sqlite3.connect(self.db, isolation_level=None)
        try:
            lock.execute("BEGIN IMMEDIATE")
            with ThreadPoolExecutor(1) as pool:
                waiting = pool.submit(other.admit, self.spec, "eventual", 2)
                try:
                    self.assertTrue(blocked.wait(2))
                    with self.assertRaises(sqlite3.OperationalError):
                        exhausted.admit(self.spec, "exhausted", 2)
                    self.assertEqual(retry_log, [1, 2])
                finally:
                    lock.commit()
                    unlock.set()
                result, created = waiting.result(timeout=3)
            self.assertTrue(created)
            self.assertEqual(calls, [1])
            self.assertEqual(self.store.get_job(result.job_id), result)
            self.assertIsNone(self.store.find_key("exhausted"))
        finally:
            lock.close()

    def test_racing_same_key_in_separate_connections(self):
        a, b = SQLiteJobRepository(self.db), SQLiteJobRepository(self.db)
        barrier = Barrier(2, timeout=3)

        def insert(store):
            barrier.wait()
            return store.admit(self.spec, "racing", 3)

        with ThreadPoolExecutor(2) as pool:
            left, right = pool.submit(insert, a), pool.submit(insert, b)
            (left_job, left_created), (right_job, right_created) = left.result(5), right.result(5)
        self.assertEqual(left_job.job_id, right_job.job_id)
        self.assertEqual(sorted((left_created, right_created)), [False, True])
        self.assertEqual(len(self.store.list_jobs()), 1)

    def test_recover_dead_owner_preserves_history_and_leaves_live_owner(self):
        dead, _ = self.store.admit(self.spec, "dead-owner", 4)
        pending, _ = self.store.admit(self.spec, "pending", 4)
        live, _ = self.store.admit(self.spec, "live-owner", 4)
        self.store.claim(live.job_id, "live", time() + 40)
        # Отдельный процесс получает аренду и аварийно завершается до записи результата.
        program = ("import os,sys,time;"
                   "from lab_school.jobs.sqlite_store import SQLiteJobRepository;"
                   "SQLiteJobRepository(sys.argv[1]).claim(sys.argv[2],'lost',time.time()-1);"
                   "os._exit(23)")
        child = subprocess.run([sys.executable, "-c", program, str(self.db), dead.job_id],
                               cwd=ROOT, capture_output=True, timeout=10)
        self.assertEqual(child.returncode, 23, child.stderr)
        outcome = cli("resume", "--db", self.db, "--workers", 2, "--queue-limit", 1)
        self.assertEqual(outcome.returncode, 0, outcome.stderr)
        result = json.loads(outcome.stdout)["jobs"]
        self.assertEqual(len(result), 2)
        self.assertEqual({row["status"] for row in result}, {"succeeded"})
        retry = self.store.find_key(f"resume:{dead.job_id}")
        self.assertGreater(retry.attempt_no, dead.attempt_no)
        self.assertEqual(self.store.get_job(dead.job_id).error_code, "interrupted")
        self.assertIsNone(self.store.get_report(dead.job_id))
        self.assertIsNotNone(self.store.get_report(retry.job_id))
        self.assertIsNotNone(self.store.get_report(pending.job_id))
        self.assertEqual(self.store.get_job(live.job_id).status, "running")
        again = cli("resume", "--db", self.db)
        self.assertEqual(json.loads(again.stdout), {"jobs": []})

    def test_cli_separate_process_submit_analysis_report_and_conflict(self):
        args = ["analyze", "--db", self.db, "--assignments", "data/assignments.json", "--submission-id",
                "sub-001", "--analyzer", "similarity-token", "--against", "sub-002", "--idempotency-key", "pair"]
        submitted = cli("submit", "data/submissions.jsonl", "--db", self.db)
        self.assertEqual(submitted.returncode, 0, submitted.stderr)
        self.assertEqual(json.loads(submitted.stdout)["duplicate"], ["sub-001"])
        result = cli(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        job = json.loads(result.stdout)["jobs"][0]
        self.assertEqual(job["status"], "succeeded")
        poll = cli("status", job["job_id"], "--db", self.db)
        self.assertEqual(json.loads(poll.stdout), job)
        report = cli("report", job["job_id"], "--db", self.db)
        self.assertEqual(report.returncode, 0, report.stderr)
        actual = json.loads(report.stdout)
        self.assertEqual(actual["findings"][0]["score"], 1.0)
        self.assertEqual(actual["config_hash"], job["config_hash"])
        reused = cli(*args)
        self.assertEqual(json.loads(reused.stdout)["jobs"][0]["job_id"], job["job_id"])
        conflict = cli(*[value if value != "sub-002" else "sub-003" for value in args])
        self.assertEqual(conflict.returncode, 2)
        self.assertEqual(json.loads(conflict.stderr)["code"], "conflict")
