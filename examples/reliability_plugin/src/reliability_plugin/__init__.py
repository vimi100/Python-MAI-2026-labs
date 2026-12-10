"""Учебный плагин без внешних эффектов: sub-002 даёт временный отказ."""
from lab_school.analyzers import LengthAnalyzer
from lab_school.contracts import AnalysisContext, make_report
from lab_school.models import AnalysisReport, Submission
from lab_school.reliability.policy import TemporaryDependencyError


class FailureDemo:
    analyzer_id = "failure-demo"
    analyzer_version = "1.0.0"

    def analyze(self, submission: Submission, context: AnalysisContext) -> AnalysisReport:
        if submission.submission_id == "sub-002":
            raise TemporaryDependencyError("Учебная зависимость недоступна")
        findings = LengthAnalyzer().analyze(submission, context).findings
        return make_report(submission, context, self.analyzer_id, self.analyzer_version, findings)
