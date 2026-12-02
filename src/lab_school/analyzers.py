from .contracts import AnalysisContext, make_report
from .models import AnalysisReport, Evidence, Finding, Submission


class LengthAnalyzer:
    analyzer_id = "length"
    analyzer_version = "1.0.0"

    def analyze(self, submission: Submission, context: AnalysisContext) -> AnalysisReport:
        findings: list[Finding] = []
        for name in ("text", "code"):
            numbers = [i for i, line in enumerate(getattr(submission, name).splitlines(), 1) if line.strip()]
            evidence = tuple(Evidence(submission.submission_id, name, n, n) for n in numbers)
            findings.append(Finding("rubric_feedback", None, evidence,
                                    f"Непустых строк в {name}: {len(numbers)}. Это размер, а не оценка качества."))
        return make_report(submission, context, self.analyzer_id, self.analyzer_version, tuple(findings))


class TemplateAnalyzer:
    analyzer_id = "template"
    analyzer_version = "1.0.0"

    def analyze(self, submission: Submission, context: AnalysisContext) -> AnalysisReport:
        # Сравниваются точные непустые строки кода; отступы и пробелы значимы.
        # Разрешение задаёт Assignment, а не недоверенное поле template_id сдачи.
        allowed = {line for line in (context.assignment.allowed_template or "").splitlines() if line.strip()}
        evidence = tuple(Evidence(submission.submission_id, "code", n, n)
                         for n, line in enumerate(submission.code.splitlines(), 1) if line in allowed)
        explanation = (f"Найдено строк разрешённого шаблона: {len(evidence)}. "
                       "Совпадение разрешено заданием и не является выводом о нарушении. "
                       "Ищутся отдельные точные непустые строки кода.")
        return make_report(submission, context, self.analyzer_id, self.analyzer_version,
                           (Finding("similarity", None, evidence, explanation),))
