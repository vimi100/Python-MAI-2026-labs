"""Состояние задания и единые правила переходов для репозиториев."""
from __future__ import annotations

import math
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Literal
from uuid import uuid4

from ..contracts import AnalysisContext, validate_report
from ..models import AnalysisReport, Assignment, Submission

Status = Literal["pending", "running", "succeeded", "failed", "cancelled", "timed_out"]
Terminal = Literal["succeeded", "failed", "cancelled", "timed_out"]
TERMINAL = frozenset({"succeeded", "failed", "cancelled", "timed_out"})


class JobConflict(ValueError):
    """Ключ или версия сдачи не соответствуют запросу."""


class JobNotFound(ValueError):
    """Задание или связанный объект отсутствует."""


class QueueFull(RuntimeError):
    """Очередь исполнителя заполнена; команда не создана."""


class LostClaim(RuntimeError):
    """Попытка больше не принадлежит этому исполнителю."""


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True, slots=True)
class AnalysisSpec:
    submission_id: str
    submission_hash: str
    analyzer_id: str
    assignment: Assignment
    config_version: str
    peer_id: str | None = None
    peer_hash: str | None = None
    plugins: bool = False

    @property
    def context(self) -> AnalysisContext:
        return AnalysisContext(self.assignment, config_version=self.config_version)

    @property
    def fingerprint(self) -> tuple[str, str, str]:
        return self.submission_hash, self.analyzer_id, self.context.config_hash


@dataclass(frozen=True, slots=True)
class AnalysisJob:
    job_id: str
    idempotency_key: str
    submission_id: str
    submission_hash: str
    analyzer_id: str
    config_hash: str
    status: Status
    attempt_no: int
    created_at: str
    updated_at: str
    started_at: str | None
    finished_at: str | None
    timeout_s: float
    spec: AnalysisSpec
    owner: str | None = None
    lease_until: float | None = None
    cancel_requested: bool = False
    error_code: str | None = None
    error_message: str | None = None

    @property
    def fingerprint(self) -> tuple[str, str, str]:
        return self.submission_hash, self.analyzer_id, self.config_hash


def new_job(spec: AnalysisSpec, key: str, attempt_no: int, timeout_s: float) -> AnalysisJob:
    validate_request(key, timeout_s)
    timestamp = now()
    return AnalysisJob(str(uuid4()), key, spec.submission_id, *spec.fingerprint,
                       "pending", attempt_no, timestamp, timestamp, None, None, timeout_s, spec)


def validate_request(key: str, timeout_s: float) -> None:
    if not key.strip():
        raise ValueError("idempotency_key должен быть непустым")
    if not math.isfinite(timeout_s) or timeout_s <= 0:
        raise ValueError("Тайм-аут должен быть конечным положительным числом")


def replay(job: AnalysisJob, spec: AnalysisSpec) -> AnalysisJob:
    if job.fingerprint != spec.fingerprint:
        raise JobConflict("Один idempotency_key использован для разных запросов")
    return job


def start(job: AnalysisJob, owner: str, lease_until: float) -> AnalysisJob:
    if job.status != "pending":
        raise LostClaim(f"Ожидался pending, получен {job.status}")
    timestamp = now()
    return replace(job, status="running", owner=owner, lease_until=lease_until,
                   started_at=timestamp, updated_at=timestamp)


def require_claim(job: AnalysisJob, owner: str) -> None:
    if job.status != "running" or job.owner != owner:
        raise LostClaim(f"Попытка {job.job_id} больше не принадлежит исполнителю")


def finish(job: AnalysisJob, status: Terminal, *,
           error_code: str | None = None, error_message: str | None = None) -> AnalysisJob:
    timestamp = now()
    return replace(job, status=status, finished_at=timestamp, updated_at=timestamp,
                   owner=None, lease_until=None, error_code=error_code, error_message=error_message)


def cancel(job: AnalysisJob) -> AnalysisJob:
    if job.status == "pending":
        return finish(replace(job, cancel_requested=True), "cancelled",
                      error_code="cancelled", error_message="Отменено до старта")
    if job.status == "running" and not job.cancel_requested:
        return replace(job, cancel_requested=True, updated_at=now())
    return job


def complete(job: AnalysisJob, owner: str, status: Terminal, report: AnalysisReport | None,
             submission: Submission, error_code: str | None,
             error_message: str | None) -> tuple[AnalysisJob, AnalysisReport | None]:
    require_claim(job, owner)
    if job.cancel_requested or status == "cancelled":
        return (finish(replace(job, cancel_requested=True), "cancelled",
                       error_code="cancelled", error_message="Отменено во время выполнения"), None)
    if (status == "succeeded") != (report is not None):
        raise ValueError("Отчёт обязателен только для succeeded")
    if report is not None:
        validate_report(report, submission, job.spec.context)
        if report.analyzer_id != job.analyzer_id:
            raise ValueError("Отчёт сформирован другим анализатором")
    return finish(job, status, error_code=error_code, error_message=error_message), report


def interrupt(job: AnalysisJob) -> AnalysisJob:
    if job.cancel_requested:
        return finish(job, "cancelled", error_code="cancelled", error_message="Отменено до восстановления")
    return finish(job, "failed", error_code="interrupted", error_message="Истекла аренда прерванной попытки")
