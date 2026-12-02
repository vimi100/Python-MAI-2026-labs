"""Эксперимент по фиксированным меткам происхождения; без порога на eval."""
from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from .comparison import IndexedSubmission

Split = Literal["tune", "eval", "public_demo"]


@dataclass(frozen=True, slots=True)
class Provenance:
    submission_id: str
    student_id: str
    assignment_id: str
    family_id: str
    split: Split
    source: str
    parent_id: str | None
    transformation: str


@dataclass(frozen=True, slots=True)
class PairLabel:
    left_id: str
    right_id: str
    split: Literal["tune", "eval"]
    derivation_relation: bool
    template_only: bool


@dataclass(frozen=True, slots=True)
class Observation:
    related: bool
    score: float | None


@dataclass(frozen=True, slots=True)
class Metrics:
    total: int
    tp: int
    fp: int
    tn: int
    fn: int
    precision: float | None
    recall: float | None
    f1: float | None
    undefined_count: int
    undefined_positive: int
    undefined_rate: float | None
    operational_recall: float | None


def validate_split(index: Mapping[str, IndexedSubmission], provenance: Sequence[Provenance],
                   labels: Sequence[PairLabel]) -> None:
    docs = {row.submission_id: row for row in provenance}
    if len(docs) != len(provenance) or docs.keys() != index.keys():
        raise ValueError("Provenance должен покрывать каждую сдачу один раз")
    families: dict[str, Split] = {}
    for value in provenance:
        entry = index[value.submission_id]
        if (entry.student_id, entry.assignment_id) != (value.student_id, value.assignment_id):
            raise ValueError(f"Provenance расходится с метаданными сдачи: {value.submission_id}")
        if (value.split not in ("tune", "eval", "public_demo")
                or not all(isinstance(text, str) and text.strip() for text in
                           (value.family_id, value.source, value.transformation))):
            raise ValueError("Неполное происхождение либо неизвестная часть корпуса")
        split = families.setdefault(value.family_id, value.split)
        if split != value.split:
            raise ValueError(f"Утечка семейства: {value.family_id}")
        if value.parent_id is not None:
            parent = docs.get(value.parent_id)
            if (parent is None or parent.submission_id == value.submission_id
                    or (parent.assignment_id, parent.family_id, parent.split)
                    != (value.assignment_id, value.family_id, value.split)):
                raise ValueError(f"Недопустимый предок: {value.submission_id}")
    seen: set[frozenset[str]] = set()
    distribution: Counter[tuple[str, bool]] = Counter()
    for label in labels:
        a, b = docs.get(label.left_id), docs.get(label.right_id)
        if (a is None or b is None or a.submission_id == b.submission_id or a.student_id == b.student_id
                or a.assignment_id != b.assignment_id or label.split not in ("tune", "eval")
                or label.split != a.split or label.split != b.split):
            raise ValueError(f"Недопустимая пара или пересечение частей: {label.left_id}, {label.right_id}")
        if (type(label.derivation_relation) is not bool or type(label.template_only) is not bool
                or label.derivation_relation != (a.family_id == b.family_id)
                or label.template_only and label.derivation_relation):
            raise ValueError("Противоречивые метки происхождения")
        key = frozenset((label.left_id, label.right_id))
        if key in seen:
            raise ValueError("Пара продублирована")
        seen.add(key)
        distribution[label.split, label.derivation_relation] += 1
    if len(distribution) != 4:
        raise ValueError("В tune и eval нужны оба класса")


def _ratio(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def measure(rows: Sequence[Observation], threshold: float) -> Metrics:
    tp = fp = tn = fn = undefined = undefined_positive = 0
    for row in rows:
        if row.score is None:
            undefined += 1
            undefined_positive += int(row.related)
        elif row.score >= threshold:
            tp += int(row.related)
            fp += int(not row.related)
        else:
            fn += int(row.related)
            tn += int(not row.related)
    return Metrics(
        len(rows), tp, fp, tn, fn, _ratio(tp, tp + fp), _ratio(tp, tp + fn),
        _ratio(2 * tp, 2 * tp + fp + fn), undefined, undefined_positive,
        _ratio(undefined, len(rows)), _ratio(tp, tp + fn + undefined_positive),
    )


def choose_threshold(tune: Sequence[Observation]) -> float:
    if not any(row.related and row.score is not None for row in tune):
        raise ValueError("В tune нет определённых положительных результатов")
    candidates = {0.0, 1.0, *(row.score for row in tune if row.score is not None)}
    return max(candidates, key=lambda threshold: (measure(tune, threshold).f1 or 0.0, threshold))
