"""Общий синхронный контракт; наследование от Analyzer не требуется."""
import math
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Protocol
from uuid import uuid4
from .errors import AnalysisFailure
from .hashing import stable_hash, submission_hash
from .models import AnalysisReport, Assignment, Evidence, Finding, Submission


class SubmissionLookup(Protocol):
    def get(self, submission_id: str) -> Submission | None: ...


@dataclass(frozen=True, slots=True)
class AnalysisContext:
    assignment: Assignment
    submissions: SubmissionLookup | None = None
    config_version: str = "core-v1"

    @property
    def config_hash(self) -> str:
        return stable_hash({"assignment": asdict(self.assignment), "config_version": self.config_version})


class Analyzer(Protocol):
    @property
    def analyzer_id(self) -> str: ...
    @property
    def analyzer_version(self) -> str: ...
    def analyze(self, submission: Submission, context: AnalysisContext) -> AnalysisReport: ...


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise AnalysisFailure(message)


def _nonempty(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def validate_report(report: AnalysisReport, submission: Submission, context: AnalysisContext) -> None:
    """Проверяет результат недоверенного расширения до выдачи пользователю."""
    _require(isinstance(report, AnalysisReport), "Ожидается AnalysisReport")
    _require(report.submission_id == submission.submission_id, "Чужая сдача в отчёте")
    _require(report.submission_hash == submission_hash(submission), "Другой хеш сдачи")
    _require(report.config_hash == context.config_hash, "Другая конфигурация")
    _require(all(_nonempty(x) for x in (report.report_id, report.analyzer_id, report.analyzer_version)), "Пустые идентификаторы")
    _require(type(report.review_required) is bool, "review_required должен быть bool")
    try:
        created = datetime.fromisoformat(report.created_at)
        _require(created.utcoffset() is not None, "Время отчёта без часового пояса")
    except (TypeError, ValueError) as exc:
        raise AnalysisFailure("Неверное время отчёта") from exc
    _require(isinstance(report.findings, tuple) and bool(report.findings), "Ожидаются непустые findings tuple")
    for finding in report.findings:
        _require(isinstance(finding, Finding), "Ожидается Finding")
        _require(finding.kind in ("rubric_feedback", "similarity", "processing_error"), "Неизвестный kind")
        score = finding.score
        _require(score is None or (type(score) in (int, float) and math.isfinite(score) and 0 <= score <= 1), "score вне 0–1")
        _require(_nonempty(finding.explanation), "Пустое пояснение")
        _require(isinstance(finding.evidence, tuple), "evidence должен быть tuple")
        for evidence in finding.evidence:
            _require(isinstance(evidence, Evidence), "Ожидается Evidence")
            _require(evidence.submission_id == submission.submission_id, "Чужая сдача в evidence")
            _require(evidence.field in ("text", "code"), "Неизвестное поле evidence")
            _require(type(evidence.start_line) is int and type(evidence.end_line) is int, "Номера строк должны быть int")
            size = len(getattr(submission, evidence.field).splitlines())
            _require(1 <= evidence.start_line <= evidence.end_line <= size, "Evidence вне исходного содержимого")


def make_report(submission: Submission, context: AnalysisContext, analyzer_id: str,
                version: str, findings: tuple[Finding, ...]) -> AnalysisReport:
    report = AnalysisReport(str(uuid4()), submission.submission_id, submission_hash(submission),
                            analyzer_id, version, context.config_hash, findings,
                            datetime.now(timezone.utc).isoformat(), False)
    validate_report(report, submission, context)
    return report
