"""Долговечный адаптер. Каждый вызов открывает своё соединение SQLite."""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from time import sleep
from typing import TypeVar

from ..errors import SubmissionError
from ..hashing import submission_hash
from ..models import AnalysisReport, Submission
from ..parsing import parse_submission
from ..reliability.schema import RELIABILITY_SCHEMA, REVIEW_SCHEMA
from .codec import dump_model, load_job, load_report
from .repository import check_spec
from .model import (
    AnalysisJob, AnalysisSpec, JobNotFound, Terminal, cancel, complete, interrupt,
    new_job, replay, require_claim, start, validate_request,
)

T = TypeVar("T")
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS submissions (
        id TEXT PRIMARY KEY, digest TEXT NOT NULL, payload TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS jobs (
        id TEXT PRIMARY KEY, idempotency_key TEXT NOT NULL UNIQUE,
        submission_id TEXT NOT NULL REFERENCES submissions(id),
        submission_hash TEXT NOT NULL, analyzer_id TEXT NOT NULL, config_hash TEXT NOT NULL,
        attempt_no INTEGER NOT NULL CHECK(attempt_no > 0),
        status TEXT NOT NULL CHECK(status IN ('pending','running','succeeded','failed','cancelled','timed_out')),
        lease_until REAL, payload TEXT NOT NULL,
        UNIQUE (submission_hash, analyzer_id, config_hash, attempt_no)
    )""",
    "CREATE INDEX IF NOT EXISTS jobs_recovery ON jobs(status, lease_until)",
    """CREATE TABLE IF NOT EXISTS reports (
        job_id TEXT PRIMARY KEY REFERENCES jobs(id), payload TEXT NOT NULL
    )""",
)


class SQLiteJobRepository:
    def __init__(self, path: str | Path, *, retries: int = 6, retry_base_s: float = 0.01,
                 on_busy: Callable[[int], None] | None = None) -> None:
        self.path = Path(path)
        if str(path) == ":memory:":
            raise ValueError("Используйте файл SQLite или MemoryJobRepository")
        if retries < 0 or retry_base_s <= 0:
            raise ValueError("Неверная политика повтора SQLite")
        self.retries = retries
        self.retry_base_s = retry_base_s
        self.on_busy = on_busy
        self._execute(self._initialize, write=True)

    @staticmethod
    def _initialize(connection: sqlite3.Connection) -> None:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1, 2, 3):
            raise ValueError(f"Версия схемы SQLite не поддерживается: {version}")
        if version == 0:
            for statement in SCHEMA:
                connection.execute(statement)
        if version < 2:
            for statement in RELIABILITY_SCHEMA:
                connection.execute(statement)
        if version < 3:
            for statement in REVIEW_SCHEMA:
                connection.execute(statement)
            connection.executemany("INSERT INTO report_identity VALUES (?,?)",
                                   ((load_report(raw).report_id, ident)
                                    for ident, raw in connection.execute("SELECT job_id,payload FROM reports")))
            connection.execute("PRAGMA user_version=3")

    def _execute(self, operation: Callable[[sqlite3.Connection], T], *, write: bool = False) -> T:
        for attempt in range(self.retries + 1):
            connection = sqlite3.connect(self.path, timeout=0, isolation_level=None)
            try:
                connection.execute("PRAGMA foreign_keys=ON")
                connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                result = operation(connection)
                connection.commit()
                return result
            except sqlite3.OperationalError as exc:
                connection.rollback()
                code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
                if code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or attempt == self.retries:
                    raise
            except BaseException:
                connection.rollback()
                raise
            finally:
                connection.close()
            if self.on_busy is not None:
                self.on_busy(attempt + 1)
            sleep(min(self.retry_base_s * 2**min(attempt, 8), 0.12))
        raise AssertionError("Исчерпан цикл повторов")

    @staticmethod
    def _get(connection: sqlite3.Connection, submission_id: str) -> Submission | None:
        row = connection.execute("SELECT payload FROM submissions WHERE id=?", (submission_id,)).fetchone()
        return parse_submission(json.loads(row[0])) if row else None

    def get(self, submission_id: str) -> Submission | None:
        return self._execute(lambda c: self._get(c, submission_id))

    def all(self) -> tuple[Submission, ...]:
        return self._execute(lambda c: tuple(parse_submission(json.loads(row[0]))
                                            for row in c.execute("SELECT payload FROM submissions ORDER BY rowid")))

    def add(self, value: Submission) -> None:
        digest = submission_hash(value)

        def operation(connection: sqlite3.Connection) -> None:
            row = connection.execute("SELECT digest FROM submissions WHERE id=?", (value.submission_id,)).fetchone()
            if row:
                if row[0] != digest:
                    raise SubmissionError("conflict", "submission_id", "Сдача уже существует с другим хешем")
                return
            connection.execute("INSERT INTO submissions VALUES (?, ?, ?)", (value.submission_id, digest, dump_model(value)))

        self._execute(operation, write=True)

    @staticmethod
    def _get_job(connection: sqlite3.Connection, job_id: str) -> AnalysisJob:
        row = connection.execute("SELECT payload FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row is None:
            raise JobNotFound(f"Задание не найдено: {job_id}")
        return load_job(row[0])

    def get_job(self, job_id: str) -> AnalysisJob:
        return self._execute(lambda c: self._get_job(c, job_id))

    @staticmethod
    def _find_key(connection: sqlite3.Connection, key: str) -> AnalysisJob | None:
        row = connection.execute("SELECT payload FROM jobs WHERE idempotency_key=?", (key,)).fetchone()
        return load_job(row[0]) if row else None

    def find_key(self, key: str) -> AnalysisJob | None:
        return self._execute(lambda c: self._find_key(c, key))

    def admit(self, spec: AnalysisSpec, key: str, timeout_s: float) -> tuple[AnalysisJob, bool]:
        validate_request(key, timeout_s)
        def operation(connection: sqlite3.Connection) -> tuple[AnalysisJob, bool]:
            previous = self._find_key(connection, key)
            if previous is not None:
                return replay(previous, spec), False
            last = connection.execute(
                "SELECT coalesce(max(attempt_no), 0) FROM jobs WHERE submission_hash=? AND analyzer_id=? AND config_hash=?",
                spec.fingerprint,
            ).fetchone()[0]
            job = new_job(spec, key, last + 1, timeout_s)
            connection.execute("INSERT INTO jobs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                               (job.job_id, job.idempotency_key, job.submission_id, *job.fingerprint, job.attempt_no,
                                job.status, job.lease_until, dump_model(job)))
            return job, True

        # Сначала проверяем существующий ключ: при иной нагрузке всегда conflict.
        previous = self.find_key(key)
        if previous is not None:
            return replay(previous, spec), False
        # Сдачи неизменяемы: эти чтения безопасны до получения блокировки записи.
        check_spec(self, spec)

        return self._execute(operation, write=True)

    @staticmethod
    def _put(connection: sqlite3.Connection, job: AnalysisJob) -> AnalysisJob:
        connection.execute("UPDATE jobs SET status=?, lease_until=?, payload=? WHERE id=?",
                           (job.status, job.lease_until, dump_model(job), job.job_id))
        return job

    def claim(self, job_id: str, owner: str, lease_until: float) -> AnalysisJob:
        return self._execute(lambda c: self._put(c, start(self._get_job(c, job_id), owner, lease_until)), write=True)

    def renew(self, job_id: str, owner: str, lease_until: float) -> AnalysisJob:
        def operation(connection: sqlite3.Connection) -> AnalysisJob:
            job = self._get_job(connection, job_id)
            require_claim(job, owner)
            return self._put(connection, replace(job, lease_until=lease_until))
        return self._execute(operation, write=True)

    def request_cancel(self, job_id: str) -> AnalysisJob:
        return self._execute(lambda c: self._put(c, cancel(self._get_job(c, job_id))), write=True)

    def settle(self, job_id: str, owner: str, status: Terminal, *, report: AnalysisReport | None = None,
               error_code: str | None = None, error_message: str | None = None) -> AnalysisJob:
        def operation(connection: sqlite3.Connection) -> AnalysisJob:
            job = self._get_job(connection, job_id)
            submission = self._get(connection, job.submission_id)
            if submission is None:
                raise JobNotFound("Исходная сдача исчезла")
            result, output = complete(job, owner, status, report, submission, error_code, error_message)
            if output is not None:
                connection.execute("INSERT INTO reports VALUES (?, ?)", (job_id, dump_model(output)))
                connection.execute("INSERT INTO report_identity VALUES (?, ?)", (output.report_id, job_id))
            return self._put(connection, result)

        return self._execute(operation, write=True)

    def get_report(self, job_id: str) -> AnalysisReport | None:
        def operation(connection: sqlite3.Connection) -> AnalysisReport | None:
            self._get_job(connection, job_id)
            row = connection.execute("SELECT payload FROM reports WHERE job_id=?", (job_id,)).fetchone()
            return load_report(row[0]) if row else None
        return self._execute(operation)

    def list_jobs(self) -> tuple[AnalysisJob, ...]:
        return self._execute(lambda c: tuple(load_job(row[0]) for row in c.execute("SELECT payload FROM jobs ORDER BY rowid")))

    def recover_expired(self, instant: float) -> tuple[AnalysisJob, ...]:
        def operation(connection: sqlite3.Connection) -> tuple[AnalysisJob, ...]:
            rows = connection.execute("SELECT payload FROM jobs WHERE status='running' AND lease_until<=?",
                                      (instant,)).fetchall()
            return tuple(self._put(connection, interrupt(load_job(row[0]))) for row in rows)
        return self._execute(operation, write=True)
