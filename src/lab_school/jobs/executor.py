"""Ограниченная очередь, наблюдение за сроком и управляемое завершение."""
from __future__ import annotations

import asyncio
import math
from collections import deque
from collections.abc import Callable
from concurrent.futures import CancelledError, ThreadPoolExecutor
from threading import Condition, Event
from time import monotonic, time
from uuid import uuid4

from ..models import AnalysisReport
from ..reliability.policy import PermanentInputError, TemporaryDependencyError
from .model import (
    AnalysisJob, AnalysisSpec, LostClaim, QueueFull, Terminal, TERMINAL, replay, validate_request,
)
from .repository import JobRepository


class Control:
    """Для адаптера в потоке: проверять срок и отмену в каждой точке ожидания."""

    def __init__(self, repository: JobRepository, job: AnalysisJob, owner: str,
                 stop: Event, lease_seconds: float) -> None:
        self._repo = repository
        self._job_id = job.job_id
        self._owner = owner
        self._deadline = monotonic() + job.timeout_s
        self._lease_seconds = lease_seconds
        self._refresh_at = monotonic() + lease_seconds / 3
        self._next_poll = 0.0
        self._stop = stop

    def check(self) -> None:
        if self._stop.is_set():
            raise CancelledError("Отмена исполнителем")
        instant = monotonic()
        if instant >= self._deadline:
            raise TimeoutError("Превышен тайм-аут анализа")
        if instant >= self._next_poll:
            if instant >= self._refresh_at:
                job = self._repo.renew(self._job_id, self._owner, time() + self._lease_seconds)
                self._refresh_at = instant + self._lease_seconds / 3
            else:
                job = self._repo.get_job(self._job_id)
                if job.status != "running" or job.owner != self._owner:
                    raise LostClaim("Потеряна аренда задания")
            self._next_poll = instant + min(0.1, self._lease_seconds / 3)
            if job.cancel_requested:
                raise CancelledError("Отмена через репозиторий")

    def pause(self, seconds: float = 0.025) -> None:
        self.check()
        self._stop.wait(min(seconds, 0.05, max(0.0, self._deadline - monotonic())))
        self.check()


Runner = Callable[[AnalysisJob, Control], AnalysisReport]


class JobExecutor:
    def __init__(self, repository: JobRepository, runner: Runner, *,
                 concurrency_limit: int, queue_limit: int, lease_seconds: float = 5.0,
                 after_compute: Callable[[AnalysisJob, AnalysisReport], None] | None = None,
                 private_errors: bool = False) -> None:
        if concurrency_limit < 1 or queue_limit < 1:
            raise ValueError("Лимиты исполнения и очереди должны быть положительными")
        if not math.isfinite(lease_seconds) or lease_seconds <= 0:
            raise ValueError("Срок аренды должен быть конечным положительным числом")
        self.repository = repository
        self._runner = runner
        self._after_compute = after_compute
        self._private_errors = private_errors
        self._lease_seconds = lease_seconds
        self.queue_limit = queue_limit
        self._owner = str(uuid4())
        self._condition = Condition()
        self._pending: deque[str] = deque()
        self._active: dict[str, Event] = {}
        self._closing = False
        self._fatal: Exception | None = None
        self._pool = ThreadPoolExecutor(max_workers=concurrency_limit, thread_name_prefix="lab-school-job")
        self._workers = tuple(self._pool.submit(self._worker) for _ in range(concurrency_limit))

    def __enter__(self) -> JobExecutor:
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.close(cancel=exc_type is not None)

    def _ensure_open(self) -> None:
        if self._fatal is not None:
            raise RuntimeError("Исполнитель остановлен из-за сбоя хранилища") from self._fatal
        if self._closing:
            raise RuntimeError("Исполнитель закрыт")

    def _enqueue(self, job: AnalysisJob) -> None:
        if job.status == "pending" and job.job_id not in self._pending and job.job_id not in self._active:
            if len(self._pending) >= self.queue_limit:
                raise QueueFull("Очередь исполнителя заполнена")
            self._pending.append(job.job_id)
            self._condition.notify_all()

    def submit(self, spec: AnalysisSpec, key: str, *, timeout_s: float) -> AnalysisJob:
        """Принимает запрос, но не ждёт выполнения. При полном буфере ключ не резервируется."""
        validate_request(key, timeout_s)
        with self._condition:
            self._ensure_open()
            previous = self.repository.find_key(key)
            if previous is not None:
                return replay(previous, spec)
            if len(self._pending) >= self.queue_limit:
                raise QueueFull("Очередь исполнителя заполнена")
            job, created = self.repository.admit(spec, key, timeout_s)
            if created:
                self._enqueue(job)
            return job

    def schedule(self, job_id: str) -> AnalysisJob:
        """Помещает ранее сохранённое pending-задание в локальную очередь."""
        with self._condition:
            self._ensure_open()
            job = self.repository.get_job(job_id)
            self._enqueue(job)
            return job

    def wait_for_space(self) -> None:
        with self._condition:
            self._condition.wait_for(lambda: len(self._pending) < self.queue_limit or self._closing)
            self._ensure_open()

    def cancel(self, job_id: str) -> AnalysisJob:
        with self._condition:
            job = self.repository.request_cancel(job_id)
            if job_id in self._pending:
                self._pending.remove(job_id)
            if job_id in self._active and job.cancel_requested:
                self._active[job_id].set()
            self._condition.notify_all()
            return job

    def wait(self) -> None:
        with self._condition:
            self._condition.wait_for(lambda: not (self._pending or self._active) or self._fatal is not None)
            if self._fatal is not None:
                raise RuntimeError("Не удалось записать состояние задания") from self._fatal

    def close(self, *, cancel: bool = False) -> None:
        try:
            with self._condition:
                self._closing = True
                self._condition.notify_all()
                if cancel:
                    active = tuple(self._active.items())
                    pending = tuple(self._pending)
                    self._pending.clear()
                    for _, stop in active:
                        stop.set()
                    for job_id in pending:
                        self.repository.request_cancel(job_id)
        finally:
            self._pool.shutdown(wait=True)
        for worker in self._workers:
            worker.result()
        if not cancel and self._fatal is not None:
            raise RuntimeError("Не удалось записать состояние задания") from self._fatal

    def _worker(self) -> None:
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self._pending or self._closing)
                if not self._pending:
                    return
                job_id = self._pending.popleft()
                stop = self._active[job_id] = Event()
                self._condition.notify_all()
            try:
                self._run(job_id, stop)
            except Exception as exc:
                with self._condition:
                    self._fatal = self._fatal or exc
                    self._closing = True
                    self._pending.clear()  # В БД остаются pending для resume.
                    self._condition.notify_all()
            finally:
                with self._condition:
                    del self._active[job_id]
                    self._condition.notify_all()

    def _run(self, job_id: str, stop: Event) -> None:
        try:
            job = self.repository.claim(job_id, self._owner, time() + self._lease_seconds)
        except LostClaim:
            return  # Уже отменено или взято другим исполнителем.
        control = Control(self.repository, job, self._owner, stop, self._lease_seconds)
        report = None
        error_code = error_message = None
        status: Terminal
        try:
            control.check()
            report = self._runner(job, control)
            control.check()
            if self._after_compute is not None:
                self._after_compute(job, report)
            status = "succeeded"
        except (CancelledError, asyncio.CancelledError) as exc:
            # Граница синхронного задания: сигнал становится наблюдаемым terminal status.
            status, error_code, error_message = "cancelled", "cancelled", (
                "Задание отменено" if self._private_errors else str(exc))
        except TimeoutError as exc:
            status, error_code, error_message = "timed_out", "timeout", (
                "Истёк срок выполнения" if self._private_errors else str(exc))
        except LostClaim:
            return
        except TemporaryDependencyError:
            status, error_code, error_message = "failed", "dependency_unavailable", "Временная недоступность зависимости"
        except PermanentInputError:
            status, error_code, error_message = "failed", "invalid_input", "Постоянная ошибка входа"
        except Exception as exc:
            message = "Необработанный отказ анализатора" if self._private_errors else str(exc)
            status, error_code, error_message = "failed", "analysis_error", message
        try:
            self.repository.settle(job_id, self._owner, status,
                                   report=report if status == "succeeded" else None,
                                   error_code=error_code, error_message=error_message)
        except LostClaim:
            return
        except Exception as exc:
            if status != "succeeded":
                raise
            try:
                self.repository.settle(job_id, self._owner, "failed",
                                       error_code="persistence_error",
                                       error_message="Не удалось сохранить результат" if self._private_errors else str(exc))
            except LostClaim:
                return
