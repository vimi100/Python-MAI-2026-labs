"""Атомарная публикация проверенного снимка в новый файл."""
from __future__ import annotations

import os
import sqlite3
import tempfile
from pathlib import Path
from time import monotonic


def copy_snapshot(source: Path, destination: Path) -> int:
    if source.resolve() == destination.resolve() or destination.exists():
        raise FileExistsError("Путь назначения должен быть новым")
    fd, filename = tempfile.mkstemp(prefix=".lab-school-copy-", dir=destination.parent)
    os.close(fd)
    temporary = Path(filename)
    try:
        # Используем file URI только для чтения, чтобы случайно не создать исходную базу.
        source_connection = sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
        try:
            target_connection = sqlite3.connect(temporary)
            try:
                deadline = monotonic() + 4

                def progress(status: int, remaining: int, total: int) -> None:
                    if (status & 0xFF) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) and monotonic() >= deadline:
                        raise TimeoutError("Не удалось получить снимок SQLite за отведённое время")

                source_connection.backup(target_connection, pages=64, progress=progress, sleep=0.025)
                if target_connection.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise ValueError("База не прошла integrity_check")
                if target_connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise ValueError("База не прошла foreign_key_check")
                version = target_connection.execute("PRAGMA user_version").fetchone()[0]
                tables = {row[0] for row in target_connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'")}
                required = {"submissions", "jobs", "reports"}
                if version >= 2:
                    required.update(("pipeline_runs", "pipeline_jobs", "pipeline_attempts"))
                if version >= 3:
                    required.update(("report_identity", "teacher_decisions"))
                if version not in (1, 2, 3) or not required <= tables:
                    raise ValueError("Файл не является поддерживаемой базой lab-school")
            finally:
                target_connection.close()
        finally:
            source_connection.close()
        # Не перезаписывает существующий файл даже при конкурентном запуске.
        os.link(temporary, destination)
        return version
    finally:
        temporary.unlink(missing_ok=True)
