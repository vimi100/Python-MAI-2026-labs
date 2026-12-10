"""Контракт истории и in-memory адаптер для первого этапа и тестов."""
from __future__ import annotations

from dataclasses import replace
from threading import RLock
from typing import Protocol

from ..errors import SubmissionError
from ..hashing import submission_hash
from ..models import AnalysisReport, Submission
from ..repository import SubmissionRepository
from .model import (
    AnalysisJob, AnalysisSpec, JobConflict, JobNotFound, Terminal,
    cancel, complete, interrupt, new_job, replay, require_claim, start, validate_request,
)


class JobRepository(SubmissionRepository, Protocol):
    def get_job(self, job_id: str) -> AnalysisJob: ...
    def find_key(self, key: str) -> AnalysisJob | None: ...
    def admit(self, spec: AnalysisSpec, key: str, timeout_s: float) -> tuple[AnalysisJob, bool]: ...
    def claim(self, job_id: str, owner: str, lease_until: float) -> AnalysisJob: ...
    def renew(self, job_id: str, owner: str, lease_until: float) -> AnalysisJob: ...
    def request_cancel(self, job_id: str) -> AnalysisJob: ...
    def settle(self, job_id: str, owner: str, status: Terminal, *,
               report: AnalysisReport | None = None, error_code: str | None = None,
               error_message: str | None = None) -> AnalysisJob: ...
    def get_report(self, job_id: str) -> AnalysisReport | None: ...
    def list_jobs(self) -> tuple[AnalysisJob, ...]: ...
    def recover_expired(self, instant: float) -> tuple[AnalysisJob, ...]: ...


def check_spec(repo: SubmissionRepository, spec: AnalysisSpec) -> Submission:
    value = repo.get(spec.submission_id)
    if value is None:
        raise JobNotFound(f"Сдача не найдена: {spec.submission_id}")
    if value.assignment_id != spec.assignment.assignment_id or submission_hash(value) != spec.submission_hash:
        raise JobConflict("Задание или хеш не соответствует сохранённой сдаче")
    if spec.peer_id is not None:
        peer = repo.get(spec.peer_id)
        if peer is None:
            raise JobNotFound(f"Сдача для сравнения не найдена: {spec.peer_id}")
        if (peer.submission_id == value.submission_id or peer.student_id == value.student_id
                or peer.assignment_id != value.assignment_id or submission_hash(peer) != spec.peer_hash):
            raise JobConflict("Для сравнения нужна версия другого студента по тому же заданию")
    elif spec.peer_hash is not None:
        raise JobConflict("Для хеша второй сдачи нужен её идентификатор")
    return value


class MemoryJobRepository:
    def __init__(self) -> None:
        self._lock = RLock()
        self._submissions: dict[str, Submission] = {}
        self._jobs: dict[str, AnalysisJob] = {}
        self._keys: dict[str, str] = {}
        self._attempts: dict[tuple[str, str, str], int] = {}
        self._reports: dict[str, AnalysisReport] = {}

    def add(self, value: Submission) -> None:
        with self._lock:
            prior = self._submissions.setdefault(value.submission_id, value)
            if submission_hash(prior) != submission_hash(value):
                raise SubmissionError("conflict", "submission_id", "Сдача уже существует с другим хешем")

    def get(self, submission_id: str) -> Submission | None:
        with self._lock:
            return self._submissions.get(submission_id)

    def all(self) -> tuple[Submission, ...]:
        with self._lock:
            return tuple(self._submissions.values())

    def get_job(self, job_id: str) -> AnalysisJob:
        with self._lock:
            try:
                return self._jobs[job_id]
            except KeyError as exc:
                raise JobNotFound(f"Задание не найдено: {job_id}") from exc

    def find_key(self, key: str) -> AnalysisJob | None:
        with self._lock:
            job_id = self._keys.get(key)
            return self.get_job(job_id) if job_id is not None else None

    def admit(self, spec: AnalysisSpec, key: str, timeout_s: float) -> tuple[AnalysisJob, bool]:
        validate_request(key, timeout_s)
        with self._lock:
            prior = self.find_key(key)
            if prior is not None:
                return replay(prior, spec), False
            check_spec(self, spec)
            fingerprint = spec.fingerprint
            attempt = self._attempts.get(fingerprint, 0) + 1
            job = new_job(spec, key, attempt, timeout_s)
            self._attempts[fingerprint] = attempt
            self._jobs[job.job_id] = job
            self._keys[key] = job.job_id
            return job, True

    def _put(self, job: AnalysisJob) -> AnalysisJob:
        self._jobs[job.job_id] = job
        return job

    def claim(self, job_id: str, owner: str, lease_until: float) -> AnalysisJob:
        with self._lock:
            return self._put(start(self.get_job(job_id), owner, lease_until))

    def renew(self, job_id: str, owner: str, lease_until: float) -> AnalysisJob:
        with self._lock:
            job = self.get_job(job_id)
            require_claim(job, owner)
            return self._put(replace(job, lease_until=lease_until))

    def request_cancel(self, job_id: str) -> AnalysisJob:
        with self._lock:
            return self._put(cancel(self.get_job(job_id)))

    def settle(self, job_id: str, owner: str, status: Terminal, *,
               report: AnalysisReport | None = None, error_code: str | None = None,
               error_message: str | None = None) -> AnalysisJob:
        with self._lock:
            job = self.get_job(job_id)
            result, output = complete(job, owner, status, report, self._submissions[job.submission_id],
                                      error_code, error_message)
            if output is not None:
                self._reports[job_id] = output
            return self._put(result)

    def get_report(self, job_id: str) -> AnalysisReport | None:
        with self._lock:
            self.get_job(job_id)
            return self._reports.get(job_id)

    def list_jobs(self) -> tuple[AnalysisJob, ...]:
        with self._lock:
            return tuple(self._jobs.values())

    def recover_expired(self, instant: float) -> tuple[AnalysisJob, ...]:
        with self._lock:
            return tuple(self._put(interrupt(job)) for job in self.list_jobs()
                         if job.status == "running" and job.lease_until is not None and job.lease_until <= instant)
