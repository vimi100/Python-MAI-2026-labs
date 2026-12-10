"""Замер восстановления одного задания после принудительного завершения процесса."""
from __future__ import annotations

import json
import platform
import subprocess
import sys
import tempfile
from pathlib import Path
from statistics import median
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
REPEATS = 3
POINTS = {"before-save": 91, "after-worker-save": 92, "before-ack": 93}


def main() -> None:
    all_rows = {}
    for point, expected_exit in POINTS.items():
        rows = []
        for n in range(REPEATS):
            with tempfile.TemporaryDirectory(prefix=f"lab4-measure-{n}-") as tmp:
                db_args = ("--db", str(Path(tmp) / "run.sqlite"), "--run-key", "experiment")
                start = perf_counter()
                crash = subprocess.run([sys.executable, str(ROOT / "scripts/fault_lab4.py"),
                                        *db_args, "--point", point], capture_output=True, timeout=20)
                failure_time = perf_counter() - start
                assert crash.returncode == expected_exit, crash.stderr
                start = perf_counter()
                recovered = subprocess.run([sys.executable, "-m", "lab_school", "reliable-resume", *db_args],
                                           capture_output=True, timeout=20, check=True)
                recovery_time = perf_counter() - start
                data = json.loads(recovered.stdout)
                count = sum(j["report_id"] is not None for j in data["jobs"])
                assert data["counts"]["succeeded"] == count == 1
                rows.append({"crash_wall_seconds": failure_time, "recovery_wall_seconds": recovery_time,
                             "attempts": data["attempts"], "retries": data["retries"], "canonical_reports": count})
        all_rows[point] = {"trials": rows,
                           "crash_median_seconds": median(row["crash_wall_seconds"] for row in rows),
                           "recovery_median_seconds": median(row["recovery_wall_seconds"] for row in rows)}
    print(json.dumps({"python": platform.python_version(), "platform": platform.platform(),
                      "repeats_per_point": REPEATS, "jobs_per_trial": 1, "lease_seconds": 0.8,
                      "retry_seed": 20261210, "measurements": all_rows}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
