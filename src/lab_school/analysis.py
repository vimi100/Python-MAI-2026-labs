from .contracts import AnalysisContext, validate_report
from .errors import AnalysisFailure
from .models import AnalysisReport
from .registry import AnalyzerRegistry
from .repository import SubmissionRepository


class AnalysisService:
    def __init__(self, repository: SubmissionRepository, registry: AnalyzerRegistry) -> None:
        self.repository = repository
        self.registry = registry

    def run(self, submission_id: str, analyzer_name: str, context: AnalysisContext) -> AnalysisReport:
        submission = self.repository.get(submission_id)
        if submission is None:
            raise AnalysisFailure(f"Неизвестная сдача: {submission_id}")
        if context.assignment.assignment_id != submission.assignment_id:
            raise AnalysisFailure("Задание контекста не соответствует сдаче")
        analyzer = self.registry.create(analyzer_name)
        try:
            report = analyzer.analyze(submission, context)
            validate_report(report, submission, context)
            if report.analyzer_id != analyzer.analyzer_id or report.analyzer_version != analyzer.analyzer_version:
                raise AnalysisFailure("Подмена идентификатора/версии анализатора")
            return report
        except Exception as exc:
            raise AnalysisFailure(f"Отказ {analyzer_name}: {exc}") from exc
