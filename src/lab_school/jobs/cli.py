"""Пакетный запуск и CLI для истории SQLite."""
from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from pathlib import Path

from ..app import build_application
from ..errors import ConfigurationError
from ..hashing import stable_hash
from ..importing import ImportSummary, import_source
from ..intake import IntakeService
from ..models import Assignment
from ..parsing import decode_json, parse_assignments
from ..sources import JSONLSource
from .adapters import ProcessAnalyzer, make_spec
from .batch import job_view, run_batch
from .executor import JobExecutor
from .model import JobNotFound, validate_request
from .recovery import RECOVERY_KEY_PREFIX, resume
from .repository import JobRepository, MemoryJobRepository
from .sqlite_store import SQLiteJobRepository


def _limits(command: argparse.ArgumentParser) -> None:
    command.add_argument("--workers", type=int, default=3)
    command.add_argument("--queue-limit", type=int, default=8)


def add_job_options(commands: argparse._SubParsersAction, analyze: argparse.ArgumentParser) -> None:
    batch = commands.add_parser("run-batch", help="ЛР 3: ограниченный пакет из JSONL (без базы)")
    batch.add_argument("paths", nargs="+", type=Path)
    batch.add_argument("--assignments", required=True, type=Path)
    batch.add_argument("--analyzer", default="length")
    batch.add_argument("--timeout", type=float, default=10)
    _limits(batch)

    analyze.add_argument("--db", type=Path, help="Сохранить задания и отчёты в SQLite")
    analyze.add_argument("--submission-id", action="append", help="Выбрать сохранённую сдачу; можно повторять")
    analyze.add_argument("--idempotency-key", help="Ключ запуска одного задания")
    analyze.add_argument("--against", help="Сохранённая сдача для similarity-token или similarity-ast")
    analyze.add_argument("--timeout", type=float, default=10)
    _limits(analyze)

    submit = commands.add_parser("submit", help="Сохранить сдачи JSONL в SQLite")
    submit.add_argument("paths", nargs="+", type=Path)
    submit.add_argument("--db", type=Path, required=True)

    status = commands.add_parser("status", help="Показать одно или все задания")
    status.add_argument("job_id", nargs="?")
    status.add_argument("--db", type=Path, required=True)

    for name, description in (("report", "Прочитать сохранённый отчёт"), ("cancel", "Запросить отмену")):
        command = commands.add_parser(name, help=description)
        command.add_argument("job_id")
        command.add_argument("--db", type=Path, required=True)

    recovery = commands.add_parser("resume", help="Продолжить pending и восстановить прерванные попытки")
    recovery.add_argument("--db", type=Path, required=True)
    _limits(recovery)


def _emit(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, allow_nan=False))


def _import(paths: list[Path], store: JobRepository) -> ImportSummary:
    intake = IntakeService(store)
    summary = ImportSummary()
    for path in paths:
        with JSONLSource(path) as source:
            summary.merge(import_source(source, intake))
    return summary


def _assignments(path: Path) -> dict[str, Assignment]:
    return {item.assignment_id: item for item in parse_assignments(decode_json(path.read_text(encoding="utf-8")))}


def _assignment(assignments: dict[str, Assignment], ident: str) -> Assignment:
    if ident not in assignments:
        raise ConfigurationError(f"Задание не найдено: {ident}")
    return assignments[ident]


def _executor(store: JobRepository, args: argparse.Namespace) -> JobExecutor:
    return JobExecutor(store, ProcessAnalyzer(store), concurrency_limit=args.workers, queue_limit=args.queue_limit)


def _run(args: argparse.Namespace, store: JobRepository, *, ephemeral: bool) -> int:
    validate_request("validation", args.timeout)
    if args.workers < 1 or args.queue_limit < 1:
        raise ConfigurationError("Лимиты исполнения и очереди должны быть положительными")
    assignments = _assignments(args.assignments)
    summary = _import(args.paths, store)
    if ephemeral:
        ids = summary.accepted
        names = [args.analyzer]
        peer = None
        explicit_key = None
        plugins = False
    else:
        ids = args.submission_id or [*summary.accepted, *summary.duplicate]
        if not ids and not args.paths:
            ids = [row.submission_id for row in store.all()]
        plugins = args.plugins
        names = args.analyzer or list(build_application(plugins=plugins).registry.names)
        peer = store.get(args.against) if args.against is not None else None
        if args.against is not None and peer is None:
            raise JobNotFound(f"Сдача для сравнения не найдена: {args.against}")
        explicit_key = args.idempotency_key
    ids = list(dict.fromkeys(ids))
    names = list(dict.fromkeys(names))
    if explicit_key is not None:
        validate_request(explicit_key, args.timeout)
        if explicit_key.startswith((RECOVERY_KEY_PREFIX, "pipe:")):
            raise ConfigurationError("Префиксы resume: и pipe: зарезервированы")
        if len(ids) * len(names) != 1:
            raise ConfigurationError("--idempotency-key применяется ровно к одному заданию")

    def requests():
        for ident in ids:
            submission = store.get(ident)
            if submission is None:
                raise JobNotFound(f"Сдача не найдена: {ident}")
            for name in names:
                spec = make_spec(submission, _assignment(assignments, submission.assignment_id), name,
                                 peer=peer, plugins=plugins)
                yield spec, explicit_key or f"auto:{stable_hash(spec.fingerprint)}", args.timeout

    with _executor(store, args) as executor:
        jobs = run_batch(executor, requests())
    _emit({"jobs": [job_view(job) for job in jobs], "import": asdict(summary)})
    return int(bool(summary.errors or any(job.status != "succeeded" for job in jobs)))


def run_job_command(args: argparse.Namespace) -> int:
    if args.command == "run-batch":
        return _run(args, MemoryJobRepository(), ephemeral=True)
    store = SQLiteJobRepository(args.db)
    if args.command == "submit":
        summary = _import(args.paths, store)
        _emit(asdict(summary))
        return int(bool(summary.errors))
    if args.command == "status":
        if args.job_id is None:
            _emit({"jobs": [job_view(job) for job in store.list_jobs()]})
        else:
            _emit(job_view(store.get_job(args.job_id)))
        return 0
    if args.command == "report":
        job = store.get_job(args.job_id)
        # Терминальный статус неизменяем; pending/running выводится как снимок до завершения.
        if job.status != "succeeded":
            _emit({"job_id": job.job_id, "status": job.status, "report": None})
            return 1
        report = store.get_report(job.job_id)
        if report is None:
            raise RuntimeError("Нарушена целостность: для succeeded отсутствует отчёт")
        _emit(asdict(report))
        return 0
    if args.command == "cancel":
        _emit(job_view(store.request_cancel(args.job_id)))
        return 0
    if args.command == "resume":
        with _executor(store, args) as executor:
            jobs = resume(executor)
        _emit({"jobs": [job_view(job) for job in jobs]})
        return int(any(job.status != "succeeded" for job in jobs))
    return _run(args, store, ephemeral=False)
