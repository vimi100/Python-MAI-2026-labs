"""ЛР 3: одинаковые входы последовательного и конкурентного режимов."""
from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import os
import platform
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from statistics import median
from time import perf_counter, sleep

from lab_school.hashing import stable_hash
from lab_school.similarity.comparison import jaccard
from lab_school.similarity.features import Template, extract_features

WORKERS = 3
JOBS = 20
REPEATS = 3
IO_DELAY = 0.035
CPU_ITERATIONS = 150


@dataclass(frozen=True)
class Load:
    model: str
    task_id: int


def run(load: Load) -> tuple[int, str]:
    if load.model == "io":
        sleep(IO_DELAY)
        return load.task_id, "ok"
    template = Template.from_text("from typing import Iterable\n")
    features = []
    for i in range(CPU_ITERATIONS):
        code = ("from typing import Iterable\n\ndef solve(values):\n"
                f"    total = {i + load.task_id}\n    for value in values:\n"
                "        if value > 0:\n            total += value ** 2\n    return total\n")
        alternate = code.replace("value in", "item in").replace("if value", "if item").replace("+= value", "+= item")
        a, b = extract_features(code, template), extract_features(alternate, template)
        features.append((jaccard(a.token.occurrences.keys(), b.token.occurrences.keys()),
                         jaccard(a.ast.occurrences.keys(), b.ast.occurrences.keys())))
    return load.task_id, stable_hash(features)


def safe_run(load: Load) -> tuple[str, int, str]:
    try:
        index, signature = run(load)
        return "ok", index, signature
    except Exception as exc:
        return "error", load.task_id, f"{type(exc).__name__}: {exc}"


def once(loads: tuple[Load, ...], mode: str) -> tuple[dict, list[tuple[str, int, str]]]:
    start = perf_counter()
    if mode == "sequential":
        result = list(map(safe_run, loads))
    elif mode == "threads":
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            result = list(pool.map(safe_run, loads))
    else:
        with ProcessPoolExecutor(max_workers=WORKERS, mp_context=mp.get_context("spawn")) as pool:
            result = list(pool.map(safe_run, loads))
    seconds = perf_counter() - start
    return {"wall_seconds": seconds, "throughput_per_second": len(loads) / seconds,
            "errors": sum(status != "ok" for status, _, _ in result)}, result


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", type=Path, default=Path(__file__).resolve().parents[1] / "reports/lab3/benchmark.json")
    args = cli.parse_args()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "python": platform.python_version(), "platform": platform.platform(),
        "logical_cpu_count": os.cpu_count(),
        "affinity_cpu_count": len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else None,
        "workers": WORKERS, "jobs": JOBS, "repeats": REPEATS, "seed": None,
        "io_seconds_per_job": IO_DELAY, "cpu_comparisons_per_job": CPU_ITERATIONS,
        "scope": "fixed synthetic loads; includes pool lifecycle; excludes SQLite and CLI orchestration",
        "runs": {},
    }
    for model, concurrent in (("io", "threads"), ("cpu", "processes")):
        loads = tuple(Load(model, i) for i in range(JOBS))
        safe_run(loads[0])  # Прогрев одного пути выполнения, вне времени.
        trials = {"sequential": [], concurrent: []}
        signatures = set()
        for _ in range(REPEATS):
            for mode in trials:
                result, outputs = once(loads, mode)
                trials[mode].append(result)
                signatures.add(stable_hash(outputs))
        assert len(signatures) == 1, f"Итоги выполнения разошлись: {model}"
        data["runs"][model] = {
            "output_sha256": signatures.pop(),
            "modes": {mode: {
                "trials": rows,
                "median_wall_seconds": median(row["wall_seconds"] for row in rows),
                "median_throughput_per_second": median(row["throughput_per_second"] for row in rows),
                "errors_total": sum(row["errors"] for row in rows),
            } for mode, rows in trials.items()},
        }
    args.out.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(data, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
