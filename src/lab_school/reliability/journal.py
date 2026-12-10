"""Долговечный список работ и история попыток поверх SQLite ЛР 3."""
from __future__ import annotations

import json
import random
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from uuid import uuid4

from ..hashing import stable_hash
from ..jobs.codec import load_report
from ..jobs.model import AnalysisSpec, JobConflict, JobNotFound, TERMINAL, now, validate_request
from ..jobs.sqlite_store import SQLiteJobRepository
from ..jobs.repository import check_spec
from ..parsing import parse_assignments
from .policy import RetryPolicy


@dataclass(frozen=True, slots=True)
class Run:
    correlation_id: str
    run_key: str
    policy: RetryPolicy
    timeout_s: float
    created_at: str


@dataclass(frozen=True, slots=True)
class Task:
    job_id: str
    spec: AnalysisSpec
    analyzer_version: str
    status: str
    due: float


@dataclass(frozen=True, slots=True)
class Attempt:
    job_id: str
    attempt_no: int
    worker_key: str


def _spec(raw: str) -> AnalysisSpec:
    value = json.loads(raw)
    value["assignment"] = parse_assignments([value["assignment"]])[0]
    return AnalysisSpec(**value)


def _run(row: sqlite3.Row | tuple) -> Run:
    ident, key, policy, timeout, created = row
    return Run(ident, key, RetryPolicy(**json.loads(policy)), timeout, created)


def _duration(start: str | None, end: str | None) -> float | None:
    if start is None or end is None:
        return None
    return max(0.0, round((datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() * 1000, 3))


_LOG_CODES = frozenset({"dependency_unavailable", "invalid_input", "analysis_error", "persistence_error",
                        "interrupted", "timeout", "cancelled"})


class SQLiteJournal(SQLiteJobRepository):
    def begin_run(self, key: str, plan: Sequence[tuple[AnalysisSpec, str]], policy: RetryPolicy,
                  timeout_s: float) -> Run:
        validate_request(key, timeout_s)
        timeout_s = float(timeout_s)
        if not plan:
            raise ValueError("Для запуска нужна хотя бы одна сдача")
        for spec, _ in plan:
            check_spec(self, spec)
        fingerprint = stable_hash({"inputs": [asdict(spec) for spec, _ in plan],
                                   "policy": asdict(policy), "timeout_s": timeout_s})

        def operation(connection: sqlite3.Connection) -> Run:
            previous = connection.execute(
                "SELECT id,run_key,policy,timeout_s,created_at,plan_hash FROM pipeline_runs WHERE run_key=?",
                (key,),
            ).fetchone()
            if previous is not None:
                if previous[-1] != fingerprint:
                    raise JobConflict("run-key уже принадлежит другому плану или политике")
                return _run(previous[:-1])
            run = Run(str(uuid4()), key, policy, timeout_s, now())
            connection.execute(
                "INSERT INTO pipeline_runs VALUES (?,?,?,?,?,?)",
                (run.correlation_id, key, fingerprint, run.created_at, json.dumps(asdict(policy)), timeout_s),
            )
            connection.executemany(
                """INSERT INTO pipeline_jobs(id,run_id,position,spec,analyzer_version,status)
                   VALUES (?,?,?,?,?,'pending')""",
                [(str(uuid4()), run.correlation_id, pos, json.dumps(asdict(spec), ensure_ascii=False), version)
                 for pos, (spec, version) in enumerate(plan)],
            )
            return run

        return self._execute(operation, write=True)

    def get_run(self, key: str) -> Run:
        row = self._execute(lambda c: c.execute(
            "SELECT id,run_key,policy,timeout_s,created_at FROM pipeline_runs WHERE run_key=?", (key,),
        ).fetchone())
        if row is None:
            raise JobNotFound("Запуск не найден")
        return _run(row)

    def tasks(self, run: Run) -> tuple[Task, ...]:
        rows = self._execute(lambda c: c.execute(
            "SELECT id,spec,analyzer_version,status,due FROM pipeline_jobs WHERE run_id=? ORDER BY position",
            (run.correlation_id,),
        ).fetchall())
        return tuple(Task(ident, _spec(spec), version, status, due) for ident, spec, version, status, due in rows)

    def plan_attempt(self, run: Run, job_id: str, instant: float) -> Attempt | None:
        def operation(connection: sqlite3.Connection) -> Attempt | None:
            state = connection.execute("SELECT status,due FROM pipeline_jobs WHERE id=? AND run_id=?",
                                       (job_id, run.correlation_id)).fetchone()
            if not state or state[0] in TERMINAL or state[1] > instant:
                return None
            previous = connection.execute(
                """SELECT attempt_no,worker_key,status FROM pipeline_attempts
                   WHERE job_id=? ORDER BY attempt_no DESC LIMIT 1""", (job_id,),
            ).fetchone()
            if previous is not None and previous[2] is None:
                return Attempt(job_id, previous[0], previous[1])
            ordinal = previous[0] + 1 if previous else 1
            if ordinal > run.policy.max_attempts:
                raise RuntimeError("Нарушена целостность лимита попыток")
            key = f"pipe:{job_id}:{ordinal}"
            connection.execute("INSERT INTO pipeline_attempts(job_id,attempt_no,worker_key) VALUES (?,?,?)",
                               (job_id, ordinal, key))
            connection.execute("UPDATE pipeline_jobs SET status='running' WHERE id=?", (job_id,))
            return Attempt(job_id, ordinal, key)

        return self._execute(operation, write=True)

    def reconcile(self, run: Run, attempt: Attempt, instant: float, *,
                  random_value: Callable[[], float] | None = None) -> bool:
        """Принять завершённую попытку один раз. Успех ссылается только на существующий отчёт."""
        rng = random_value or random.Random(
            f"{run.policy.seed}:{attempt.job_id}:{attempt.attempt_no}"
        ).random

        def operation(connection: sqlite3.Connection) -> bool:
            row = connection.execute(
                """SELECT a.status,j.status FROM pipeline_attempts a JOIN pipeline_jobs j ON j.id=a.job_id
                   WHERE a.job_id=? AND a.attempt_no=? AND a.worker_key=? AND j.run_id=?""",
                (attempt.job_id, attempt.attempt_no, attempt.worker_key, run.correlation_id),
            ).fetchone()
            if row is None:
                raise JobNotFound("Попытка не найдена")
            if row[0] is not None or row[1] in TERMINAL:
                return False
            physical = self._find_key(connection, attempt.worker_key)
            if physical is None or physical.status not in TERMINAL:
                return False
            code = physical.error_code
            if code is not None and code not in _LOG_CODES:
                code = "analysis_error"
            category = None if physical.status == "succeeded" else run.policy.classify(code)
            can_retry = run.policy.allows_retry(code, attempt.attempt_no)
            delay = run.policy.delay(attempt.attempt_no, rng) if can_retry else None
            target_status = "pending" if can_retry else physical.status
            canonical = physical.job_id if physical.status == "succeeded" else None
            connection.execute(
                """UPDATE pipeline_attempts SET status=?,error_code=?,duration_ms=?,category=?,retry_delay_ms=?
                   WHERE job_id=? AND attempt_no=?""",
                (physical.status, code, _duration(physical.started_at, physical.finished_at), category,
                 delay * 1000 if delay is not None else None, attempt.job_id, attempt.attempt_no),
            )
            connection.execute(
                "UPDATE pipeline_jobs SET status=?,due=?,canonical_job_id=? WHERE id=?",
                (target_status, instant + delay if delay is not None else 0, canonical, attempt.job_id),
            )
            return True

        return self._execute(operation, write=True)

    def diagnostics(self, run: Run) -> dict:
        def operation(connection: sqlite3.Connection) -> dict:
            counts = {key: 0 for key in ("pending", "running", "succeeded", "failed", "cancelled", "timed_out")}
            jobs: list[dict] = []
            events: list[dict] = []
            for ident, state, report_json in connection.execute(
                """SELECT j.id,j.status,r.payload FROM pipeline_jobs j
                   LEFT JOIN reports r ON r.job_id=j.canonical_job_id WHERE j.run_id=? ORDER BY j.position""",
                (run.correlation_id,),
            ):
                counts[state] += 1
                jobs.append({"job_id": ident, "status": state,
                             "report_id": load_report(report_json).report_id if report_json else None})
            for row in connection.execute(
                """SELECT j.id,a.attempt_no,coalesce(a.status,w.status,'pending'),a.duration_ms,
                          a.error_code,j.analyzer_version,a.category,a.retry_delay_ms
                   FROM pipeline_attempts a JOIN pipeline_jobs j ON j.id=a.job_id
                   LEFT JOIN jobs w ON w.idempotency_key=a.worker_key
                   WHERE j.run_id=? ORDER BY j.position,a.attempt_no""", (run.correlation_id,),
            ):
                job_id, ordinal, state, duration_ms, error_code, version, category, delay_ms = row
                events.append({
                    "correlation_id": run.correlation_id, "job_id": job_id, "attempt_no": ordinal,
                    "status": state, "duration_ms": duration_ms, "error_code": error_code,
                    "analyzer_version": version, "category": category, "retry_delay_ms": delay_ms,
                })
            return {
                "correlation_id": run.correlation_id, "created_at": run.created_at, "counts": counts,
                "attempts": len(events), "retries": sum(e["attempt_no"] > 1 for e in events),
                "processing_ms": round(sum(e["duration_ms"] or 0 for e in events), 3),
                "jobs": jobs, "events": events,
            }

        return self._execute(operation)
