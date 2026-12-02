import copy
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from lab_school.analyzers import LengthAnalyzer, TemplateAnalyzer
from lab_school.app import build_application
from lab_school.contracts import AnalysisContext, validate_report
from lab_school.errors import AnalysisFailure, ConfigurationError
from lab_school.importing import import_source
from lab_school.models import Assignment, Evidence
from lab_school.parsing import parse_assignments, parse_submission
from lab_school.registry import AnalyzerRegistry
from lab_school.sources import InMemorySource, JSONLSource
from lab_school.timing import timed
from test_intake import DATA, sample


class ContractTests(unittest.TestCase):
    def setUp(self):
        self.raw = sample()
        self.value = parse_submission(self.raw)
        self.assignment = parse_assignments(json.loads((DATA / 'assignments.json').read_text()))[0]
        self.context = AnalysisContext(self.assignment)

    def test_shared_source_contract(self):
        raw = self.raw
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'submissions.jsonl'
            path.write_text(json.dumps(raw) + '\n', encoding='utf-8')
            with JSONLSource(path) as file_source:
                for source in (file_source, InMemorySource([raw])):
                    with self.subTest(source=type(source).__name__):
                        app = build_application()
                        result = import_source(source, app.intake)
                        self.assertEqual(result.accepted, [raw['submission_id']])
                        self.assertFalse(result.errors)
                        self.assertEqual(app.repository.all(), (self.value,))

    def test_shared_analyzer_contract(self):
        for analyzer in (LengthAnalyzer(), TemplateAnalyzer()):
            with self.subTest(analyzer=analyzer.analyzer_id):
                original = copy.deepcopy(self.value)
                report = analyzer.analyze(self.value, self.context)
                validate_report(report, self.value, self.context)
                self.assertEqual(report.analyzer_id, analyzer.analyzer_id)
                self.assertTrue(report.analyzer_version)
                self.assertTrue(all(f.score is None for f in report.findings))
                self.assertEqual(original, self.value)
                for finding in report.findings:
                    for evidence in finding.evidence:
                        lines = getattr(self.value, evidence.field).splitlines()
                        self.assertLessEqual(evidence.end_line, len(lines))
                        self.assertGreaterEqual(evidence.start_line, 1)

    def test_original_line_numbers_and_exact_match(self):
        raw = self.raw
        raw.update(text='\n  \r\nПояснение\n', code='\nheader\n\n header\nheader\n', template_id=None)
        value = parse_submission(raw)
        context = AnalysisContext(Assignment(value.assignment_id, 'header\n\n', ()))
        length = LengthAnalyzer().analyze(value, context)
        self.assertEqual([e.start_line for e in length.findings[0].evidence], [3])
        self.assertEqual([e.start_line for e in length.findings[1].evidence], [2, 4, 5])
        template = TemplateAnalyzer().analyze(value, context)
        self.assertEqual([e.start_line for e in template.findings[0].evidence], [2, 5])
        self.assertIn('разрешено', template.findings[0].explanation)
        self.assertEqual(value.code, raw['code'])

    def test_no_template_and_empty_code(self):
        value = replace(self.value, code='')
        context = AnalysisContext(Assignment(value.assignment_id, None, ()))
        for analyzer in (LengthAnalyzer(), TemplateAnalyzer()):
            validate_report(analyzer.analyze(value, context), value, context)
        self.assertEqual(TemplateAnalyzer().analyze(value, context).findings[0].evidence, ())

    def test_invalid_report_contract(self):
        report = LengthAnalyzer().analyze(self.value, self.context)
        finding = report.findings[0]
        variants = [replace(report, submission_id='alien'), replace(report, submission_hash='bad'),
                    replace(report, config_hash='bad'), replace(report, analyzer_version=''),
                    replace(report, review_required=1), replace(report, findings=[]),
                    replace(report, created_at='2026-01-01'), replace(report, created_at='bad'),
                    replace(report, findings=(replace(finding, explanation=' '),)),
                    replace(report, findings=(replace(finding, kind='unknown'),))]
        for score in (True, -1, 2, float('nan'), float('inf'), '1'):
            variants.append(replace(report, findings=(replace(finding, score=score),)))
        for evidence in (Evidence('alien', 'code', 1, 1), Evidence(self.value.submission_id, 'bad', 1, 1),
                         Evidence(self.value.submission_id, 'code', 0, 1),
                         Evidence(self.value.submission_id, 'code', 2, 1),
                         Evidence(self.value.submission_id, 'code', 1, 999),
                         Evidence(self.value.submission_id, 'code', True, 1)):
            variants.append(replace(report, findings=(replace(finding, evidence=(evidence,)),)))
        for bad in variants:
            with self.subTest(bad=bad), self.assertRaises(AnalysisFailure):
                validate_report(bad, self.value, self.context)

    def test_context_hash_changes_with_assignment(self):
        other = AnalysisContext(replace(self.assignment, allowed_template='other'))
        self.assertNotEqual(self.context.config_hash, other.config_hash)
        self.assertNotEqual(self.context.config_hash, replace(self.context, config_version='v2').config_hash)

    def test_analysis_failure_and_bad_result_do_not_overwrite(self):
        app = build_application()
        app.intake.accept(self.raw)
        class Broken:
            analyzer_id = 'broken'
            analyzer_version = '1'
            def analyze(self, submission, context):
                raise RuntimeError('deliberate failure')
        app.registry.register('broken', Broken)
        with self.assertRaises(AnalysisFailure):
            app.analysis.run(self.value.submission_id, 'broken', self.context)
        class Invalid(Broken):
            analyzer_id = 'invalid'
            def analyze(self, submission, context):
                return None
        app.registry.register('invalid', Invalid)
        with self.assertRaises(AnalysisFailure):
            app.analysis.run(self.value.submission_id, 'invalid', self.context)
        self.assertEqual(app.repository.get(self.value.submission_id), self.value)
        with self.assertRaises(AnalysisFailure):
            app.analysis.run('missing', 'length', self.context)
        with self.assertRaises(AnalysisFailure):
            app.analysis.run(self.value.submission_id, 'length', AnalysisContext(replace(self.assignment, assignment_id='other')))

    def test_third_analyzer_without_service_changes(self):
        # Structural typing: это не подкласс базового анализатора.
        class Third:
            analyzer_id = 'third'
            analyzer_version = '1.0.0'
            def analyze(self, submission, context):
                result = LengthAnalyzer().analyze(submission, context)
                return replace(result, analyzer_id=self.analyzer_id)
        app = build_application()
        app.registry.register('third', Third)
        app.intake.accept(self.raw)
        self.assertEqual(app.analysis.run(self.value.submission_id, 'third', self.context).analyzer_id, 'third')

    def test_file_closed_on_completion_break_and_error(self):
        for mode in ('complete', 'break', 'error'):
            source = JSONLSource(DATA / 'submissions.jsonl')
            try:
                with source:
                    self.assertFalse(source.closed)
                    for record in source:
                        if mode == 'break':
                            break
                        if mode == 'error':
                            raise RuntimeError('consumer failed')
            except RuntimeError:
                self.assertEqual(mode, 'error')
            self.assertTrue(source.closed)
        with self.assertRaises(RuntimeError):
            list(JSONLSource(DATA / 'submissions.jsonl'))

    def test_memory_source_isolates_changes(self):
        raw = sample()
        source = InMemorySource([raw])
        raw['code'] = 'outside mutation'
        first = next(iter(source))
        first.data['code'] = 'consumer mutation'
        self.assertEqual(next(iter(source)).data, self.raw)

    def test_jsonl_errors_continue_and_keep_line_numbers(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'broken.jsonl'
            second = dict(self.raw, submission_id='second')
            path.write_text(json.dumps(self.raw) + '\n{broken\n\n' + json.dumps(second) + '\n')
            app = build_application()
            with JSONLSource(path) as source:
                result = import_source(source, app.intake)
            self.assertEqual(result.accepted, [self.value.submission_id, 'second'])
            self.assertEqual([e.line for e in result.errors], [2, 3])
            self.assertTrue(source.closed)

    def test_registry_errors(self):
        registry = AnalyzerRegistry()
        registry.register('length', LengthAnalyzer)
        with self.assertRaises(ConfigurationError):
            registry.register('length', LengthAnalyzer)
        with self.assertRaises(ConfigurationError):
            registry.create('missing')
        registry.register('wrong-name', LengthAnalyzer)
        with self.assertRaises(ConfigurationError):
            registry.create('wrong-name')

    def test_plugin_discovery_collision_and_import_failure(self):
        class Entry:
            name = 'length'
            def load(self):
                return LengthAnalyzer
        registry = AnalyzerRegistry()
        with patch('lab_school.registry.entry_points', return_value=[Entry()]):
            registry.load_plugins()
            self.assertIsInstance(registry.create('length'), LengthAnalyzer)
            with self.assertRaises(ConfigurationError):
                registry.load_plugins()
        class BrokenEntry:
            name = 'broken'
            def load(self):
                raise ImportError('missing module')
        registry = AnalyzerRegistry()
        with patch('lab_school.registry.entry_points', return_value=[Entry(), BrokenEntry()]):
            with self.assertRaises(ConfigurationError):
                registry.load_plugins()
        self.assertEqual(registry.names, ())  # Загрузка не оставила частичный реестр.

    def test_typed_timing_metadata_and_exception(self):
        measurements = []
        @timed(measurements)
        def plus(value: int) -> int:
            """Документация."""
            return value + 1
        self.assertEqual(plus(2), 3)
        self.assertEqual(plus.__name__, 'plus')
        self.assertEqual(plus.__doc__, 'Документация.')
        self.assertEqual(plus.__wrapped__(2), 3)
        self.assertEqual(plus.__annotations__, plus.__wrapped__.__annotations__)
        @timed(measurements)
        def fail():
            raise ValueError('original')
        with self.assertRaisesRegex(ValueError, 'original'):
            fail()
        self.assertEqual(len(measurements), 2)
        self.assertTrue(all(m.duration_ms >= 0 for m in measurements))
