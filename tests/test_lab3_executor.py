import multiprocessing as mp
import unittest
from concurrent.futures import CancelledError
from functools import partial
from pathlib import Path
from threading import Event, Lock

from lab_school.importing import import_source
from lab_school.intake import IntakeService
from lab_school.models import Assignment
from lab_school.sources import JSONLSource
from lab_school.jobs.adapters import ProcessAnalyzer, SlowAdapter, make_spec
from lab_school.jobs.batch import wait_admit
from lab_school.jobs.executor import JobExecutor
from lab_school.jobs.model import QueueFull
from lab_school.jobs.repository import MemoryJobRepository

ROOT = Path(__file__).resolve().parents[1]


def fixture():
    store = MemoryJobRepository()
    with JSONLSource(ROOT / "data/submissions.jsonl") as source:
        import_source(source, IntakeService(store))
    value = store.all()[0]
    return store, make_spec(value, Assignment(value.assignment_id, None, ()), "length")


def hang(value, *, entered):
    entered.set()
    Event().wait()  # Намеренно нет Control; используется только в отдельном процессе.


class ExecutorTests(unittest.TestCase):
    def test_twenty_jobs_worker_limit_and_no_lost_results(self):
        store, spec = fixture()
        three_entered, release = Event(), Event()
        lock = Lock()
        active = peak = 0
        base = SlowAdapter(store, gate=release)

        def runner(job, control):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
                if active == 3:
                    three_entered.set()
            try:
                return base(job, control)
            finally:
                with lock:
                    active -= 1

        with JobExecutor(store, runner, concurrency_limit=3, queue_limit=20) as executor:
            jobs = [executor.submit(spec, f"batch-{n}", timeout_s=4) for n in range(20)]
            self.assertTrue(three_entered.wait(2))
            with lock:
                self.assertEqual(active, 3)
            release.set()
            executor.wait()
        self.assertEqual((peak, active), (3, 0))
        self.assertEqual({store.get_job(job.job_id).status for job in jobs}, {"succeeded"})
        self.assertTrue(all(store.get_report(job.job_id) for job in jobs))

    def test_queue_overflow_cancellation_before_and_while_running(self):
        store, spec = fixture()
        release, entered, exited = Event(), Event(), Event()
        base = SlowAdapter(store, gate=release, entered=entered)

        def runner(job, control):
            try:
                return base(job, control)
            finally:
                exited.set()

        with JobExecutor(store, runner, concurrency_limit=1, queue_limit=1) as executor:
            active = executor.submit(spec, "active", timeout_s=4)
            self.assertTrue(entered.wait(2))
            pending = executor.submit(spec, "pending", timeout_s=4)
            with self.assertRaises(QueueFull):
                executor.submit(spec, "overflow", timeout_s=4)
            self.assertEqual(executor.submit(spec, "pending", timeout_s=4).job_id, pending.job_id)
            self.assertIsNone(store.find_key("overflow"))
            self.assertEqual(len(store.all()), 12)
            self.assertEqual(executor.cancel(pending.job_id).status, "cancelled")
            self.assertIsNone(store.get_job(pending.job_id).started_at)
            executor.cancel(active.job_id)
            executor.wait()
        self.assertTrue(exited.is_set())
        self.assertEqual(store.get_job(active.job_id).status, "cancelled")
        self.assertIsNone(store.get_report(active.job_id))

    def test_timeout_and_failure_do_not_lose_remaining_result(self):
        store, spec = fixture()
        wait_forever = SlowAdapter(store, gate=Event())
        fail, ok = SlowAdapter(store, fail=True), SlowAdapter(store)

        def runner(job, control):
            if job.idempotency_key == "deadline":
                return wait_forever(job, control)
            return (fail if job.idempotency_key == "error" else ok)(job, control)

        with JobExecutor(store, runner, concurrency_limit=1, queue_limit=1) as executor:
            first = executor.submit(spec, "deadline", timeout_s=0.08)
            second = wait_admit(executor, lambda: executor.submit(spec, "error", timeout_s=2))
            third = wait_admit(executor, lambda: executor.submit(spec, "success", timeout_s=2))
            executor.wait()
        self.assertEqual([store.get_job(j.job_id).status for j in (first, second, third)],
                         ["timed_out", "failed", "succeeded"])
        self.assertEqual(store.get_job(second.job_id).error_code, "analysis_error")
        self.assertIsNotNone(store.get_report(third.job_id))

    def test_noncooperative_child_is_reaped_on_cancel(self):
        store, spec = fixture()
        entered = mp.get_context("spawn").Event()
        previous = {process.pid for process in mp.active_children()}
        with JobExecutor(store, ProcessAnalyzer(store, partial(hang, entered=entered)),
                         concurrency_limit=1, queue_limit=1) as executor:
            job = executor.submit(spec, "hard-cancel", timeout_s=5)
            self.assertTrue(entered.wait(3))
            self.assertTrue({p.pid for p in mp.active_children()} - previous)
            executor.cancel(job.job_id)
            executor.wait()
        self.assertEqual(store.get_job(job.job_id).status, "cancelled")
        self.assertFalse({p.pid for p in mp.active_children()} - previous)

    def test_noncooperative_child_is_reaped_at_deadline(self):
        store, spec = fixture()
        entered = mp.get_context("spawn").Event()
        previous = {process.pid for process in mp.active_children()}
        with JobExecutor(store, ProcessAnalyzer(store, partial(hang, entered=entered)),
                         concurrency_limit=1, queue_limit=1) as executor:
            job = executor.submit(spec, "hard-timeout", timeout_s=1.5)
            self.assertTrue(entered.wait(1.3))
            executor.wait()
        self.assertEqual(store.get_job(job.job_id).status, "timed_out")
        self.assertFalse({p.pid for p in mp.active_children()} - previous)

    def test_cancellation_signal_becomes_cancelled(self):
        store, spec = fixture()

        def runner(job, control):
            raise CancelledError("cooperative cancellation")

        with JobExecutor(store, runner, concurrency_limit=1, queue_limit=1) as executor:
            job = executor.submit(spec, "signal", timeout_s=2)
            executor.wait()
        self.assertEqual(store.get_job(job.job_id).status, "cancelled")

    def test_many_short_child_processes_complete_concurrently(self):
        store, spec = fixture()
        previous = {process.pid for process in mp.active_children()}
        with JobExecutor(store, ProcessAnalyzer(store), concurrency_limit=3, queue_limit=2) as executor:
            jobs = []
            for n in range(20):
                job = wait_admit(executor, lambda: executor.submit(spec, f"process-{n}", timeout_s=10))
                jobs.append(job)
            executor.wait()
        outcomes = [store.get_job(j.job_id) for j in jobs]
        self.assertEqual(len(outcomes), 20)
        self.assertEqual({j.status for j in outcomes}, {"succeeded"},
                         [j.error_message for j in outcomes if j.status != "succeeded"])
        self.assertFalse({p.pid for p in mp.active_children()} - previous)
