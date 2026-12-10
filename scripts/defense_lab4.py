"""Сквозной запуск: декларация, отчёт, ручная история, видимая обратная связь."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"


def cli(*args, expected=0):
    result = subprocess.run([sys.executable, "-m", "lab_school", *map(str, args)],
                            capture_output=True, encoding="utf-8", timeout=20)
    if result.returncode != expected:
        raise RuntimeError(f"CLI: код {result.returncode}, ожидался {expected}: {result.stderr}")
    return json.loads(result.stdout)


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="lab4-demo-") as folder:
        db = Path(folder) / "demo.sqlite"
        summary = cli("submit", DATA / "submissions.jsonl", "--db", db)
        ident = "sub-003"
        student = next(row for row in map(json.loads, (DATA / "submissions.jsonl").read_text(
            encoding="utf-8").splitlines()) if row["submission_id"] == ident)
        assert student["ai_declaration"]["used"]
        batch = cli("reliable-run", "--db", db, "--run-key", "declaration",
                    "--assignments", DATA / "assignments.json", "--submission-id", ident,
                    "--analyzer", "declaration", "--plugins")
        report_id = batch["jobs"][0]["report_id"]
        reviews = ("--db", db, "--report-id", report_id)
        before = cli("decisions", *reviews)
        assert before == {"decisions": []}
        # Пример вручную задаваемых значений, не подстановка из score.
        cli("decide", *reviews, "--teacher-id", "demo-teacher-a", "--outcome", "needs_clarification",
            "--rationale", "Внутренняя запись учебного сценария", "--feedback", "Уточните, как проверили подсказки.")
        cli("decide", *reviews, "--teacher-id", "demo-teacher-b", "--outcome", "no_issue",
            "--rationale", "Учебное решение после пояснения", "--feedback", "Декларация принята.")
        history = cli("decisions", *reviews)
        snapshot = Path(folder) / "snapshot.sqlite"
        restored = Path(folder) / "restored.sqlite"
        cli("backup", "--db", db, "--output", snapshot)
        cli("restore", "--backup", snapshot, "--db", restored)
        feedback = cli("feedback", "--db", restored, "--report-id", report_id, "--student-id", student["student_id"])
        assert len(history["decisions"]) == len(feedback["feedback"]) == 2
        assert feedback["report"]["report_id"] == report_id
        assert "Внутренняя запись учебного сценария" not in str(feedback)

        faulty = cli("reliable-run", "--db", db, "--run-key", "faulty-plugin",
                     "--assignments", DATA / "assignments.json", "--submission-id", "sub-001",
                     "--submission-id", "sub-002", "--submission-id", "sub-003", "--analyzer", "failure-demo",
                     "--plugins", "--config", ROOT / "configs/lab4-retries.toml", expected=1)
        assert (faulty["counts"]["succeeded"], faulty["counts"]["failed"], faulty["retries"]) == (2, 1, 2)

        lab2 = DATA / "lab2"
        cli("submit", lab2 / "submissions.jsonl", "--db", db)
        comparison = []
        for config in ("assignments_without_lab2_template.json", "assignments.json"):
            run = cli("reliable-run", "--db", db, "--run-key", config, "--assignments", lab2 / config,
                      "--submission-id", "eval-short1-base", "--analyzer", "similarity-token",
                      "--against", "eval-short2-base")
            pair_report = cli("feedback", "--db", db, "--report-id", run["jobs"][0]["report_id"],
                              "--student-id", "student-eval-short1-base")["report"]
            comparison.append({"assignments": config, "score": pair_report["findings"][0]["score"],
                               "config_hash": pair_report["config_hash"]})
        assert comparison[0]["score"] > 0 and comparison[1]["score"] is None
        assert comparison[0]["config_hash"] != comparison[1]["config_hash"]

        print(json.dumps({"imported": len(summary["accepted"]), "submitted_ai_declaration": student["ai_declaration"],
                          "before_manual_review": before, "manual_history": history, "restored_student_view": feedback,
                          "faulty_plugin": faulty, "template_change": comparison}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
