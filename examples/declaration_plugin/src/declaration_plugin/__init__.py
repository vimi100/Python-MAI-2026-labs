"""Третий анализатор — отдельный устанавливаемый пакет, plugin API v1."""
from lab_school.contracts import AnalysisContext, make_report
from lab_school.models import AnalysisReport, Finding, Submission


class DeclarationAnalyzer:
    analyzer_id = "declaration"
    analyzer_version = "1.0.0"

    def analyze(self, submission: Submission, context: AnalysisContext) -> AnalysisReport:
        declaration = submission.ai_declaration
        complete = bool(declaration.tool and declaration.tool.strip() and declaration.purpose and declaration.purpose.strip())
        explanation = ("ИИ не заявлен; детали не требуются." if not declaration.used else
                       "Декларация ИИ заполнена." if complete else "При used=true нужны инструмент и цель.")
        # Внешний валидатор уже гарантирует complete для корректно принятых сдач.
        # У декларации нет строк text/code, поэтому evidence пустой.
        return make_report(submission, context, self.analyzer_id, self.analyzer_version,
                           (Finding("rubric_feedback", None, (), explanation),))
