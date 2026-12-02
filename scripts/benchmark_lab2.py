"""Замер этапов read → validate → два набора признаков → индекс.

Для сравнения версий запустите тот же файл с разными PYTHONPATH:
один указывает на src рабочего дерева lab-2-stage-a, второй — на текущий src.
"""
from __future__ import annotations

import argparse
import cProfile
import gc
import hashlib
import json
import platform
import pstats
import random
import statistics
import tempfile
import tracemalloc
from pathlib import Path
from time import perf_counter

from lab_school.models import Assignment
from lab_school.similarity.pipeline import load_index

ROOT = Path(__file__).resolve().parents[1]
SEED = 20261202
SIZES = (100, 1000, 5000)
REPEATS = 3
TEMPLATE = "from typing import Iterable\n"
ASSIGNMENTS = (Assignment("load", TEMPLATE, ()),)


def build_load(path: Path, size: int) -> None:
    rng = random.Random(SEED)
    symbols = ("value", "item", "number", "element")
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        for i in range(size):
            name = rng.choice(symbols)
            factor = rng.randrange(2, 20)
            # Уникальный литерал в каждой сдаче, чтобы не измерять только повтор одного файла.
            code = (
                TEMPLATE + f"\ndef solve(values):\n    result = {i}\n"
                f"    for {name} in values:\n        if {name} >= 0:\n"
                f"            result = result + {factor} * {name} ** 2\n    return result\n"
            )
            row = {
                "schema_version": 1, "submission_id": f"load-{i}", "student_id": f"student-load-{i}",
                "assignment_id": "load", "submitted_at": "2026-12-02T12:00:00+03:00",
                "text": "Синтетическая нагрузка", "code": code, "template_id": "load-import",
                "ai_declaration": {"used": False, "tool": None, "purpose": None, "verified_by_student": False},
            }
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")


def index_checksum(index: dict) -> str:
    """Сверяет ключи, координаты, маски и ошибки методов без учёта порядка dict."""
    digest = hashlib.sha256()
    for ident, entry in sorted(index.items()):
        f = entry.features
        digest.update(repr((ident, entry.submission_hash, entry.template_hash, entry.line_count,
                            f.template_ranges, f.token.issue, f.ast.issue,
                            sorted(f.token.occurrences.items()), sorted(f.ast.occurrences.items()))).encode())
    return digest.hexdigest()


def profile_load(path: Path, report: Path) -> None:
    profiler = cProfile.Profile()
    profiler.runcall(load_index, path, ASSIGNMENTS)
    with report.open("w", encoding="utf-8") as stream:
        stats = pstats.Stats(profiler, stream=stream).strip_dirs().sort_stats("cumulative")
        stats.print_stats(28)


def run_series(path: Path, size: int) -> dict:
    times: list[float] = []
    peaks: list[int] = []
    for _ in range(REPEATS):
        gc.collect()
        start = perf_counter()
        index, errors = load_index(path, ASSIGNMENTS)
        times.append(perf_counter() - start)
        assert len(index) == size and not errors
        del index
    for _ in range(REPEATS):
        gc.collect()
        tracemalloc.start()
        try:
            index, errors = load_index(path, ASSIGNMENTS)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert len(index) == size and not errors
        del index
        peaks.append(peak)
    index, errors = load_index(path, ASSIGNMENTS)
    assert len(index) == size and not errors
    return {
        "size": size, "wall_time_s": times, "wall_time_median_s": statistics.median(times),
        "peak_python_bytes": peaks, "peak_python_median_bytes": statistics.median(peaks),
        "feature_checksum": index_checksum(index),
        "input_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--phase", choices=("before", "after"), required=True)
    cli.add_argument("--out", type=Path, default=ROOT / "reports/lab2")
    args = cli.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    result = {
        "phase": args.phase, "python": platform.python_version(), "platform": platform.platform(),
        "machine": platform.machine(), "seed": SEED, "repeats_per_metric": REPEATS,
        "workload": "read, validate, tokenize, AST, retain index; no all-pairs comparison",
        "profile_size": 1000, "rows": [],
    }
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "load.jsonl"
        build_load(path, 100)
        load_index(path, ASSIGNMENTS)  # Прогрев.
        for size in SIZES:
            build_load(path, size)
            result["rows"].append(run_series(path, size))
            if size == result["profile_size"]:
                profile_load(path, args.out / f"profile_{args.phase}.txt")
    (args.out / f"benchmark_{args.phase}.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
