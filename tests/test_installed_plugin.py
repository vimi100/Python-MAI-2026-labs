"""Интеграционная проверка реально установленного внешнего entry point."""
import importlib.util
import unittest
from dataclasses import replace
from lab_school.app import build_application
from lab_school.contracts import AnalysisContext, validate_report
from lab_school.models import Assignment
from test_intake import sample


@unittest.skipUnless(importlib.util.find_spec('declaration_plugin'), 'Установите examples/declaration_plugin')
class InstalledPluginTests(unittest.TestCase):
    def test_real_entry_point_and_shared_report_contract(self):
        app = build_application(plugins=True)
        self.assertIn('declaration', app.registry.names)
        for used in (False, True):
            raw = sample()
            raw['submission_id'] += str(used)
            raw['ai_declaration'].update(used=used, tool='ChatGPT' if used else None,
                                         purpose='Проверка' if used else None)
            submission = app.intake.accept(raw).submission
            context = AnalysisContext(Assignment(submission.assignment_id, None, ()), app.repository)
            for name in app.registry.names:
                with self.subTest(name=name, used=used):
                    report = app.analysis.run(submission.submission_id, name, context)
                    validate_report(report, submission, context)
                    self.assertEqual(report.analyzer_id, name)
                    self.assertEqual(submission, app.repository.get(submission.submission_id))

    def test_declaration_checker_detects_incomplete_domain_fixture(self):
        app = build_application(plugins=True)
        submission = app.intake.accept(sample()).submission
        # Такую запись parser не принимает; отдельно проверяем логику расширения.
        malformed = replace(submission, ai_declaration=replace(submission.ai_declaration, used=True))
        context = AnalysisContext(Assignment(submission.assignment_id, None, ()))
        report = app.registry.create('declaration').analyze(malformed, context)
        self.assertIn('нужны инструмент и цель', report.findings[0].explanation)
