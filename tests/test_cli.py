import contextlib
import io
import json
import unittest
from lab_school.cli import main
from test_intake import DATA


class CLITests(unittest.TestCase):
    def call(self, args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(args)
        return code, out.getvalue(), err.getvalue()

    def test_valid_import(self):
        code, out, err = self.call(['import', str(DATA / 'submissions.jsonl')])
        self.assertEqual(code, 0)
        self.assertFalse(err)
        self.assertEqual(len(json.loads(out)['accepted']), 12)

    def test_duplicate_and_conflict_in_one_process(self):
        code, out, err = self.call(['import', str(DATA / 'submissions.jsonl'), str(DATA / 'invalid_submissions.jsonl')])
        data = json.loads(out)
        self.assertEqual(code, 1)
        self.assertFalse(err)
        self.assertEqual(len(data['accepted']), 12)
        self.assertEqual(data['duplicate'], ['sub-001'])
        self.assertEqual(len(data['errors']), 18)
        self.assertEqual(data['errors'][0]['code'], 'conflict')
        self.assertEqual(data['errors'][0]['line'], 2)

    def test_full_analysis(self):
        code, out, err = self.call(['analyze', str(DATA / 'submissions.jsonl'), '--assignments', str(DATA / 'assignments.json')])
        data = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual(len(data['reports']), 24)
        self.assertFalse(data['analysis_errors'])

    def test_missing_file_and_unknown_analyzer(self):
        for args in (['import', str(DATA / 'missing')],
                     ['analyze', str(DATA / 'submissions.jsonl'), '--assignments', str(DATA / 'assignments.json'), '--analyzer', 'unknown']):
            code, out, err = self.call(args)
            self.assertEqual(code, 2)
            self.assertFalse(out)
            self.assertEqual(json.loads(err)['code'], 'application_error')
