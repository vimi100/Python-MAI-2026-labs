"""Фиксированный эксперимент на tune/eval и демонстрация нового шаблона."""
from __future__ import annotations

import argparse
import hashlib
import json
import platform
from collections import Counter
from dataclasses import asdict
from pathlib import Path

from lab_school.parsing import decode_json, parse_assignments
from lab_school.similarity.comparison import compare_pair, pair_score
from lab_school.similarity.evaluation import Observation, PairLabel, Provenance, choose_threshold, measure, validate_split
from lab_school.similarity.features import METHODS, METHOD_VERSION, REPORT_VERSION
from lab_school.similarity.pipeline import load_index

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data/lab2"


def read(path: Path):
    return decode_json(path.read_text(encoding="utf-8"))


def dump(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", type=Path, default=ROOT / "reports/lab2")
    args = cli.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    inputs = [DATA / name for name in ("submissions.jsonl", "assignments.json", "provenance.json", "pairs.json",
                                        "assignments_without_lab2_template.json")]
    index, errors = load_index(inputs[0], parse_assignments(read(inputs[1])))
    alternative, alternative_errors = load_index(inputs[0], parse_assignments(read(inputs[4])))
    if errors or alternative_errors:
        raise ValueError(f"Корпус невалиден: {errors or alternative_errors}")
    provenance = [Provenance(**row) for row in read(inputs[2])]
    labels = [PairLabel(**row) for row in read(inputs[3])]
    validate_split(index, provenance, labels)
    counts = Counter(row.split for row in provenance)
    families = {split: len({row.family_id for row in provenance if row.split == split}) for split in counts}
    result = {
        "report_version": REPORT_VERSION,
        "python": platform.python_version(),
        "inputs_sha256": {file.name: hashlib.sha256(file.read_bytes()).hexdigest() for file in inputs},
        "corpus_size": len(index), "submissions_by_split": counts, "families_by_split": families,
        "pairs_by_split": Counter(row.split for row in labels),
        "positive_by_split": Counter(row.split for row in labels if row.derivation_relation),
        "template_only_pairs": Counter(row.split for row in labels if row.template_only),
        "threshold_policy": "max F1 on determinate tune pairs, ties choose higher score; >= threshold",
        "abstention_policy": "exclude None from confusion matrix; report coverage and operational recall",
        "methods": {},
    }
    diagnostics: dict[str, dict] = {}
    fingerprints: set[str] = set()
    with (args.out / "scores.jsonl").open("w", encoding="utf-8", newline="\n") as stream:
        for method in METHODS:
            scored = [Observation(label.derivation_relation, pair_score(index[label.left_id], index[label.right_id], method))
                      for label in labels]
            tune = [obs for label, obs in zip(labels, scored, strict=True) if label.split == "tune"]
            threshold = choose_threshold(tune)
            evaluation = [obs for label, obs in zip(labels, scored, strict=True) if label.split == "eval"]
            result["methods"][method] = {
                "analyzer_version": METHOD_VERSION[method], "threshold": threshold,
                "tune": asdict(measure(tune, threshold)), "eval": asdict(measure(evaluation, threshold)),
            }
            for label, obs in zip(labels, scored, strict=True):
                row = {**asdict(label), "method": method, "score": obs.score, "threshold": threshold,
                       "review_required": obs.score is not None and obs.score >= threshold}
                stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
            for name, left, right in (
                ("renaming", "eval-a-base", "eval-a-rename"),
                ("independent_same_idiom", "eval-c-base", "eval-d-base"),
                ("syntax_refusal", "eval-b-base", "eval-b-syntax"),
                ("unsupported_scope", "tune-c-base", "tune-c-exact"),
            ):
                report = compare_pair(index[left], index[right], method, threshold=threshold)
                diagnostics.setdefault(name, {})[method] = asdict(report)
            left, right = "eval-short1-base", "eval-short2-base"
            before = compare_pair(alternative[left], alternative[right], method, threshold=threshold)
            after = compare_pair(index[left], index[right], method, threshold=threshold)
            assert before.config_hash != after.config_hash
            assert before.report_version == after.report_version == REPORT_VERSION
            fingerprints.add(after.template_hash)
            diagnostics.setdefault("allowed_template", {})[method] = {
                "without_new_template": asdict(before), "with_new_template": asdict(after),
            }
    assert len(fingerprints) == 1
    dump(args.out / "evaluation.json", result)
    dump(args.out / "diagnostics.json", diagnostics)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
