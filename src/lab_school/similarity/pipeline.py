"""Read → validate → features поверх моделей и источников ЛР 1."""
from __future__ import annotations

import heapq
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path

from ..errors import Issue, SubmissionError
from ..hashing import submission_hash
from ..importing import ImportErrorItem
from ..models import Assignment, Submission
from ..parsing import parse_submission
from ..sources import JSONLSource, SubmissionSource
from .comparison import IndexedSubmission, PairResult, compare_pair, eligible, pair_score
from .features import FeatureSet, Method, Template, extract_features, normalize_newlines, source_lines

Extractor = Callable[[str, Template], FeatureSet]


def make_index_entry(submission: Submission, template: Template, *,
                     digest: str | None = None, extractor: Extractor = extract_features) -> IndexedSubmission:
    return IndexedSubmission(
        submission.submission_id, submission.student_id, submission.assignment_id,
        digest if digest is not None else submission_hash(submission),
        len(source_lines(normalize_newlines(submission.code))), template.config_hash, extractor(submission.code, template),
    )


def iter_features(source: SubmissionSource, assignments: Iterable[Assignment], *,
                  extractor: Extractor = extract_features) -> Iterator[IndexedSubmission | ImportErrorItem]:
    templates = {a.assignment_id: Template.from_text(a.allowed_template) for a in assignments}
    seen: dict[str, str] = {}
    for row in source:
        issue = row.error
        if issue is None:
            try:
                submission = parse_submission(row.data)
                template = templates.get(submission.assignment_id)
                if template is None:
                    raise SubmissionError("unknown_assignment", "assignment_id", "Задание не найдено")
                digest = submission_hash(submission)
                prior = seen.get(submission.submission_id)
                if prior == digest:
                    continue
                if prior is not None:
                    raise SubmissionError("conflict", "submission_id", "Идентификатор занят другой версией")
                entry = make_index_entry(submission, template, digest=digest, extractor=extractor)
                seen[submission.submission_id] = digest
                yield entry
            except SubmissionError as exc:
                issue = exc.issue
            except UnicodeEncodeError:
                issue = Issue("schema_error", "$", "Символ нельзя закодировать в UTF-8")
        if issue is not None:
            yield ImportErrorItem(row.source, row.line, issue.code, issue.field, issue.message)


def load_index(path: Path, assignments: Iterable[Assignment], *,
               extractor: Extractor = extract_features) -> tuple[dict[str, IndexedSubmission], list[ImportErrorItem]]:
    index: dict[str, IndexedSubmission] = {}
    errors: list[ImportErrorItem] = []
    with JSONLSource(path) as source:
        for record in iter_features(source, assignments, extractor=extractor):
            if isinstance(record, IndexedSubmission):
                index[record.submission_id] = record
            else:
                errors.append(record)
    return index, errors


def top_k(query: IndexedSubmission, candidates: Iterable[IndexedSubmission], method: Method, *,
          k: int, threshold: float | None = None) -> list[PairResult]:
    if k < 1:
        raise ValueError("k должен быть положительным")

    def scored() -> Iterator[tuple[float, str, IndexedSubmission]]:
        for other in candidates:
            if eligible(query, other):
                if query.template_hash != other.template_hash:
                    raise ValueError("Нельзя смешивать разные конфигурации шаблона")
                score = pair_score(query, other, method)
                if score is not None:
                    yield (-score, other.submission_id, other)

    return [compare_pair(query, other, method, threshold=threshold)
            for _, _, other in heapq.nsmallest(k, scored(), key=lambda row: row[:2])]
