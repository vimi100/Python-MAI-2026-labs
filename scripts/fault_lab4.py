"""Учебные точки аварии: процесс действительно завершается без finally."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from lab_school.importing import import_source
from lab_school.intake import IntakeService
from lab_school.jobs.adapters import analyzer_version, make_spec
from lab_school.parsing import decode_json, parse_assignments
from lab_school.reliability.journal import SQLiteJournal
from lab_school.reliability.pipeline import execute_pipeline
from lab_school.reliability.policy import RetryPolicy
from lab_school.sources import JSONLSource

ROOT = Path(__file__).resolve().parents[1]
EXIT_CODES = {"before-save": 91, "after-worker-save": 92, "before-ack": 93}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--run-key", required=True)
    parser.add_argument("--point", required=True, choices=EXIT_CODES)
    args = parser.parse_args()
    journal = SQLiteJournal(args.db)
    with JSONLSource(ROOT / "data/submissions.jsonl") as source:
        import_source(source, IntakeService(journal))
    submission = journal.get("sub-001")
    assert submission is not None
    assignments = parse_assignments(decode_json((ROOT / "data/assignments.json").read_text(encoding="utf-8")))
    assignment = next(a for a in assignments if a.assignment_id == submission.assignment_id)
    spec = make_spec(submission, assignment, "length")
    run = journal.begin_run(args.run_key, [(spec, analyzer_version("length"))],
                            RetryPolicy(base_seconds=0), timeout_s=6)

    def crash(*_) -> None:
        os._exit(EXIT_CODES[args.point])

    diagnostic = execute_pipeline(
        journal, run, lease_seconds=0.8,
        after_compute=crash if args.point == "before-save" else None,
        after_worker_save=crash if args.point == "after-worker-save" else None,
        after_commit=crash if args.point == "before-ack" else None,
    )
    print(json.dumps(diagnostic, ensure_ascii=False))


if __name__ == "__main__":
    main()
