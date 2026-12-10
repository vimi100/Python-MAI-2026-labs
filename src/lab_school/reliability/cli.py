"""Команды надёжного конвейера и диагностического отчёта."""
from __future__ import annotations

import argparse
import contextlib
import json
import os
from dataclasses import asdict
from pathlib import Path

from ..errors import ConfigurationError
from ..jobs.adapters import analyzer_version, make_spec
from ..jobs.model import JobNotFound
from ..parsing import decode_json, parse_assignments
from .backup import copy_snapshot
from .journal import SQLiteJournal
from .pipeline import execute_pipeline
from .policy import load_policy
from .review import OUTCOMES, ReviewRepository

RELIABLE_COMMANDS = {"reliable-run", "reliable-resume", "diagnostics"}
REVIEW_COMMANDS = {"decide", "decisions", "feedback"}
RELEASE_COMMANDS = RELIABLE_COMMANDS | REVIEW_COMMANDS | {"backup", "restore"}


def add_release_commands(commands: argparse._SubParsersAction) -> None:
    plan = commands.add_parser("reliable-run", help="ЛР 4: создать или повторить надёжный пакет")
    plan.add_argument("--assignments", required=True, type=Path)
    plan.add_argument("--submission-id", action="append", help="Сохранённая сдача; можно повторять")
    plan.add_argument("--analyzer", default="length")
    plan.add_argument("--against", help="Вторая сдача для методов сходства")
    plan.add_argument("--plugins", action="store_true", help="Разрешить доверенные установленные расширения")
    plan.add_argument("--timeout", type=float, default=10)
    plan.add_argument("--config", type=Path, help="TOML с таблицей [retries]")
    recovery = commands.add_parser("reliable-resume", help="Восстановить пакет из SQLite-журнала")
    diagnostics = commands.add_parser("diagnostics", help="Прочитать структурированные события пакета")
    for command in (plan, recovery, diagnostics):
        command.add_argument("--db", required=True, type=Path)
        command.add_argument("--run-key", required=True)


    decide = commands.add_parser("decide", help="Добавить ручное решение преподавателя")
    decide.add_argument("--teacher-id", required=True)
    decide.add_argument("--outcome", choices=OUTCOMES, required=True)
    decide.add_argument("--rationale", default="")
    decide.add_argument("--feedback", help="Сообщение, разрешённое для показа студенту")
    decisions = commands.add_parser("decisions", help="История решений для преподавателя")
    feedback = commands.add_parser("feedback", help="Отчёт и разрешённые сообщения для студента")
    feedback.add_argument("--student-id", required=True)
    for command in (decide, decisions, feedback):
        command.add_argument("--db", required=True, type=Path)
        command.add_argument("--report-id", required=True)

    backup = commands.add_parser("backup", help="Создать снимок SQLite в новом файле")
    backup.add_argument("--db", required=True, type=Path)
    backup.add_argument("--output", required=True, type=Path)
    restore = commands.add_parser("restore", help="Восстановить снимок в новый файл SQLite")
    restore.add_argument("--backup", required=True, type=Path)
    restore.add_argument("--db", required=True, type=Path)


def _emit(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, allow_nan=False))


def run_release_command(args: argparse.Namespace) -> int:
    if args.command in REVIEW_COMMANDS:
        reviews = ReviewRepository(args.db)
        if args.command == "decide":
            decision = reviews.decide(args.report_id, args.teacher_id, args.outcome, args.rationale, args.feedback)
            _emit(asdict(decision))
        elif args.command == "decisions":
            _emit({"decisions": [asdict(row) for row in reviews.history(args.report_id)]})
        else:
            _emit(reviews.student_report(args.report_id, args.student_id))
        return 0
    if args.command in ("backup", "restore"):
        source, destination = (args.db, args.output) if args.command == "backup" else (args.backup, args.db)
        _emit({"schema_version": copy_snapshot(source, destination)})
        return 0
    store = SQLiteJournal(args.db)
    if args.command == "reliable-run":
        assignments = {a.assignment_id: a for a in parse_assignments(
            decode_json(args.assignments.read_text(encoding="utf-8")))}
        identifiers = list(dict.fromkeys(args.submission_id)) if args.submission_id else [
            s.submission_id for s in store.all()
        ]
        peer = store.get(args.against) if args.against else None
        if args.against and peer is None:
            raise JobNotFound("Сдача для сравнения не найдена")
        policy = load_policy(args.config)
        if policy.retry_timeouts and (args.plugins or args.analyzer not in
                                      {"length", "template", "similarity-token", "similarity-ast"}):
            raise ConfigurationError("Повтор по тайм-ауту разрешён только для встроенных чистых анализаторов")
        plan = []
        # Даже import/конструктор плагина может писать в stdout или stderr.
        with open(os.devnull, "w", encoding="utf-8") as sink, contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
            try:
                version = analyzer_version(args.analyzer, plugins=args.plugins)
            except ConfigurationError:
                raise ConfigurationError("Анализатор не найден или не удалось загрузить расширение") from None
            for ident in identifiers:
                submission = store.get(ident)
                if submission is None:
                    raise JobNotFound("Сдача не найдена")
                assignment = assignments.get(submission.assignment_id)
                if assignment is None:
                    raise ConfigurationError("Для сдачи не задана конфигурация задания")
                plan.append((make_spec(submission, assignment, args.analyzer, peer=peer, plugins=args.plugins), version))
        run = store.begin_run(args.run_key, plan, policy, args.timeout)
    else:
        run = store.get_run(args.run_key)
    data = store.diagnostics(run) if args.command == "diagnostics" else execute_pipeline(store, run)
    _emit(data)
    return int(args.command != "diagnostics" and any(n for status, n in data["counts"].items() if status != "succeeded"))
