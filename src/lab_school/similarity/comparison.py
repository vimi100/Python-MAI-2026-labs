"""Чистое попарное сравнение; I/O и поиск кандидатов живут отдельно."""
from __future__ import annotations

from collections.abc import Set
from dataclasses import dataclass
from typing import Literal, TypeVar

from ..hashing import stable_hash
from ..models import Evidence
from .features import METHOD_VERSION, REPORT_VERSION, FeatureKey, FeatureSet, Method, Span

T = TypeVar("T")
Status = Literal["ok", "insufficient_data", "method_error"]


@dataclass(frozen=True, slots=True)
class IndexedSubmission:
    submission_id: str
    student_id: str
    assignment_id: str
    submission_hash: str
    line_count: int
    template_hash: str
    features: FeatureSet


@dataclass(frozen=True, slots=True)
class PairEvidence:
    left: Evidence
    right: Evidence


@dataclass(frozen=True, slots=True)
class PairResult:
    report_version: str
    method: Method
    analyzer_version: str
    config_hash: str
    assignment_id: str
    left_id: str
    right_id: str
    left_hash: str
    right_hash: str
    template_hash: str
    left_template: tuple[Evidence, ...]
    right_template: tuple[Evidence, ...]
    status: Status
    score: float | None
    threshold: float | None
    review_required: bool
    evidence: tuple[PairEvidence, ...]
    explanation: str
    left_issue: str | None
    right_issue: str | None


def eligible(left: IndexedSubmission, right: IndexedSubmission) -> bool:
    return (left.assignment_id == right.assignment_id
            and left.student_id != right.student_id
            and left.submission_id != right.submission_id)


def jaccard(left: Set[T], right: Set[T]) -> float | None:
    common = len(left & right)
    total = len(left) + len(right) - common
    return common / total if total else None


def _evidence(value: IndexedSubmission, span: Span) -> Evidence:
    if not 1 <= span.start_line <= span.end_line <= value.line_count:
        raise ValueError(f"Evidence за пределами исходника {value.submission_id}")
    return Evidence(value.submission_id, "code", span.start_line, span.end_line)


def pair_score(left: IndexedSubmission, right: IndexedSubmission, method: Method) -> float | None:
    """Быстрый проход для ранжирования и метрик без построения объектов отчёта."""
    a = left.features.for_method(method)
    b = right.features.for_method(method)
    if a.issue or b.issue:
        return None
    return jaccard(a.occurrences.keys(), b.occurrences.keys())


def compare_pair(left: IndexedSubmission, right: IndexedSubmission, method: Method, *,
                 threshold: float | None = None, limit: int = 3) -> PairResult:
    if not eligible(left, right):
        raise ValueError("Нужны разные студенты и сдачи одного задания")
    if left.template_hash != right.template_hash:
        raise ValueError("Нельзя смешивать разные конфигурации шаблона")
    if limit < 0:
        raise ValueError("Лимит evidence не может быть отрицательным")
    if threshold is not None and not 0 <= threshold <= 1:
        raise ValueError("Порог должен быть числом от 0 до 1")
    a = left.features.for_method(method)
    b = right.features.for_method(method)
    score = pair_score(left, right, method)
    shared: set[FeatureKey] = set()
    if a.issue or b.issue:
        status: Status = "method_error"
        explanation = "Метод отказался сравнивать код; причины указаны отдельно для каждой сдачи."
    elif score is None:
        status = "insufficient_data"
        explanation = "После исключения разрешённого шаблона не осталось признаков ни у одной стороны."
    else:
        status = "ok"
        shared = a.occurrences.keys() & b.occurrences.keys()
        explanation = "Доля общих признаков после исключения разрешённого шаблона. Сходство не доказывает нарушение."
    matches = tuple(
        PairEvidence(_evidence(left, a.occurrences[key]), _evidence(right, b.occurrences[key]))
        for key in sorted(shared, key=lambda x: (a.occurrences[x], b.occurrences[x], x))[:limit]
    )
    config_hash = stable_hash({
        "method": METHOD_VERSION[method], "template_hash": left.template_hash,
        "threshold": threshold, "evidence_limit": limit,
    })
    return PairResult(
        REPORT_VERSION, method, METHOD_VERSION[method], config_hash, left.assignment_id,
        left.submission_id, right.submission_id, left.submission_hash, right.submission_hash,
        left.template_hash,
        tuple(_evidence(left, span) for span in left.features.template_ranges),
        tuple(_evidence(right, span) for span in right.features.template_ranges),
        status, score, threshold, score is not None and threshold is not None and score >= threshold,
        matches, explanation, a.issue, b.issue,
    )
