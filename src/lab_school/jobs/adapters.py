"""Адаптация синхронного анализа к прерываемому исполнению."""
from __future__ import annotations

import asyncio
import json
import multiprocessing as mp
import os
from contextlib import redirect_stderr, redirect_stdout
from collections.abc import Callable
from concurrent.futures import CancelledError
from dataclasses import dataclass
from multiprocessing.connection import wait
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread

from ..app import build_application
from ..contracts import make_report
from ..errors import AnalysisFailure, ConfigurationError
from ..hashing import stable_hash, submission_hash
from ..models import AnalysisReport, Assignment, Finding, Submission
from ..similarity.comparison import compare_pair
from ..similarity.features import METHOD_VERSION, Method, Template
from ..similarity.pipeline import make_index_entry
from ..reliability.policy import PermanentInputError, TemporaryDependencyError
from .codec import dump_model, load_report
from .executor import Control
from .model import AnalysisJob, AnalysisSpec
from .repository import JobRepository, check_spec

# multiprocessing.start() may reap earlier children via its global registry.
# Serialize lifecycle calls across supervisor threads; analysis and waiting stay concurrent.
_PROCESS_LIFECYCLE = Lock()

PAIR_METHODS: dict[str, Method] = {"similarity-token": "token", "similarity-ast": "ast"}


def analyzer_version(analyzer_id: str, *, plugins: bool = False) -> str:
    if analyzer_id in PAIR_METHODS:
        return METHOD_VERSION[PAIR_METHODS[analyzer_id]]
    return build_application(plugins=plugins).registry.create(analyzer_id).analyzer_version


def make_spec(submission: Submission, assignment: Assignment, analyzer_id: str, *,
              peer: Submission | None = None, plugins: bool = False) -> AnalysisSpec:
    paired = analyzer_id in PAIR_METHODS
    if paired != (peer is not None):
        raise ConfigurationError("Для similarity-token/ast нужен --against; для остальных он не применяется")
    version = analyzer_version(analyzer_id, plugins=plugins)
    digest = submission_hash(peer) if peer is not None else None
    identity = stable_hash({"runner": "lab3-v1", "analyzer_version": version, "peer_hash": digest})
    return AnalysisSpec(submission.submission_id, submission_hash(submission), analyzer_id,
                        assignment, f"lab3-v1:{identity}", peer.submission_id if peer else None,
                        digest, plugins)


@dataclass(frozen=True, slots=True)
class AnalysisInput:
    spec: AnalysisSpec
    submission: Submission
    peer: Submission | None = None


def analyze_sync(value: AnalysisInput) -> AnalysisReport:
    spec, submission, peer = value.spec, value.submission, value.peer
    method = PAIR_METHODS.get(spec.analyzer_id)
    current = make_spec(submission, spec.assignment, spec.analyzer_id, peer=peer, plugins=spec.plugins)
    if current.fingerprint != spec.fingerprint:
        raise AnalysisFailure("Версия анализатора изменилась: создайте новый запрос")
    if method is None:
        app = build_application(plugins=spec.plugins)
        app.repository.add(submission)
        try:
            return app.analysis.run(submission.submission_id, spec.analyzer_id, spec.context)
        except AnalysisFailure as exc:
            if isinstance(exc.__cause__, (TemporaryDependencyError, PermanentInputError)):
                raise exc.__cause__ from None
            raise
    if peer is None:
        raise AnalysisFailure("Вторая сдача не передана")
    template = Template.from_text(spec.assignment.allowed_template)
    pair = compare_pair(make_index_entry(submission, template), make_index_entry(peer, template), method)
    explanation = pair.explanation + f" Вторая сдача: {peer.submission_id}."
    if pair.status == "method_error":
        explanation += " " + "; ".join(s for s in (pair.left_issue, pair.right_issue) if s)
    kind = "processing_error" if pair.status == "method_error" else "similarity"
    # В контракте ЛР 1 evidence относится к основной сдаче. Двусторонний отчёт доступен через compare.
    finding = Finding(kind, pair.score, tuple(item.left for item in pair.evidence), explanation)
    return make_report(submission, spec.context, spec.analyzer_id, pair.analyzer_version, (finding,))


def _exit_with_parent() -> None:
    parent = mp.parent_process()
    if parent is not None:
        wait([parent.sentinel])
        os._exit(1)


def _child(target: Callable[[AnalysisInput], AnalysisReport], value: AnalysisInput, output: Path,
           private_errors: bool) -> None:
    Thread(target=_exit_with_parent, daemon=True).start()
    try:
        if private_errors:
            # stdout/stderr Python-уровня плагина не попадают в CLI или диагностику.
            with open(os.devnull, "w", encoding="utf-8") as sink, redirect_stdout(sink), redirect_stderr(sink):
                report = target(value)
        else:
            report = target(value)
        if not isinstance(report, AnalysisReport):
            raise AnalysisFailure("Адаптер вернул объект вне контракта AnalysisReport")
        state, result = "succeeded", dump_model(report)
    except TemporaryDependencyError:
        state, result = "dependency_unavailable", "Временная недоступность зависимости"
    except PermanentInputError:
        state, result = "invalid_input", "Постоянная ошибка входа"
    except (asyncio.CancelledError, CancelledError):
        state, result = "cancelled", "Отменено адаптером"
    except Exception as exc:
        state, result = "failed", "Необработанный отказ анализатора" if private_errors else f"{type(exc).__name__}: {exc}"
    output.write_text(json.dumps((state, result), ensure_ascii=False), encoding="utf-8")



class ProcessAnalyzer:
    """Один дочерний процесс на активное задание; синхронный код может зависнуть."""

    def __init__(self, repository: JobRepository,
                 target: Callable[[AnalysisInput], AnalysisReport] = analyze_sync, *,
                 private_errors: bool = False) -> None:
        self.repository = repository
        self.target = target
        self.context = mp.get_context("spawn")
        self.private_errors = private_errors

    def __call__(self, job: AnalysisJob, control: Control) -> AnalysisReport:
        submission = check_spec(self.repository, job.spec)
        peer = self.repository.get(job.spec.peer_id) if job.spec.peer_id else None
        value = AnalysisInput(job.spec, submission, peer)
        # Файл находится в приватном временном каталоге и создаётся только нашим дочерним процессом.
        with TemporaryDirectory(prefix="lab-school-job-") as directory:
            output = Path(directory) / "result"
            process = self.context.Process(target=_child, args=(self.target, value, output, self.private_errors))
            with _PROCESS_LIFECYCLE:
                control.check()
                process.start()
            try:
                # sentinel сигнализирует о выходе, не блокируя чтением частичного результата.
                while not wait([process.sentinel], timeout=0.025):
                    control.check()
                with _PROCESS_LIFECYCLE:
                    process.join()
                    exitcode = process.exitcode
                control.check()
                if exitcode != 0:
                    raise AnalysisFailure(f"Процесс анализатора завершился с кодом {exitcode}")
                state, result = json.loads(output.read_text(encoding="utf-8"))
                if state == "cancelled":
                    raise CancelledError(result)
                if state == "dependency_unavailable":
                    raise TemporaryDependencyError(result)
                if state == "invalid_input":
                    raise PermanentInputError(result)
                if state != "succeeded":
                    raise AnalysisFailure(result)
                return load_report(result)
            finally:
                with _PROCESS_LIFECYCLE:
                    if process.is_alive():
                        process.terminate()
                        process.join(0.2)
                        if process.is_alive():
                            process.kill()
                    process.join()
                    process.close()


class SlowAdapter:
    """Управляемый тестовый адаптер: работа, отказ, задержка или ожидание события."""

    def __init__(self, repository: JobRepository, *, gate: Event | None = None,
                 entered: Event | None = None, fail: bool = False, delay: float = 0.0) -> None:
        self.repository, self.gate, self.entered, self.fail, self.delay = repository, gate, entered, fail, delay

    def __call__(self, job: AnalysisJob, control: Control) -> AnalysisReport:
        from time import monotonic
        if self.entered is not None:
            self.entered.set()
        until = monotonic() + self.delay
        while monotonic() < until or (self.gate is not None and not self.gate.is_set()):
            control.pause()
        if self.fail:
            raise AnalysisFailure("Управляемая ошибка адаптера")
        submission = check_spec(self.repository, job.spec)
        return analyze_sync(AnalysisInput(job.spec, submission))
