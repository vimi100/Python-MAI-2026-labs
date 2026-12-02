from dataclasses import dataclass, field
from .errors import Issue, SubmissionError
from .intake import IntakeService
from .sources import SubmissionSource


@dataclass(frozen=True, slots=True)
class ImportErrorItem:
    source: str
    line: int
    code: str
    field: str
    message: str


@dataclass(slots=True)
class ImportSummary:
    accepted: list[str] = field(default_factory=list)
    duplicate: list[str] = field(default_factory=list)
    errors: list[ImportErrorItem] = field(default_factory=list)

    def merge(self, other: "ImportSummary") -> None:
        self.accepted.extend(other.accepted)
        self.duplicate.extend(other.duplicate)
        self.errors.extend(other.errors)


def import_source(source: SubmissionSource, service: IntakeService) -> ImportSummary:
    result = ImportSummary()
    for row in source:
        issue: Issue | None = row.error
        if issue is None:
            try:
                accepted = service.accept(row.data)
                target = result.accepted if accepted.status == "accepted" else result.duplicate
                target.append(accepted.submission.submission_id)
            except SubmissionError as exc:
                issue = exc.issue
        if issue is not None:
            result.errors.append(ImportErrorItem(row.source, row.line, issue.code, issue.field, issue.message))
    return result
