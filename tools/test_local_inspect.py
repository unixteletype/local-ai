import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from project_repair import run
from local_inspect import retrieve, analyze


class InspectTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        run(['git', 'init', '-q'], self.root)
        (self.root / 'src').mkdir()
        (self.root / 'src/lib.rs').write_text('fn repair() {\n    let original = "cache";\n}\n')
        (self.root / 'src/secret.rs').write_text('// cache PRIVATE\n')
        (self.root / 'src/link.rs').symlink_to('secret.rs')
        run(['git', 'add', 'src'], self.root)
        run(['git', '-c', 'user.name=Fixture', '-c', 'user.email=test@example.invalid',
             'commit', '-qm', 'Fixture'], self.root)
        (self.root / 'src/lib.rs').write_text('// cache UNSAVED\n')
        (self.root / 'src/untracked.rs').write_text('// cache UNTRACKED\n')

    def test_retrieves_committed_source_only(self):
        report = retrieve(self.root, ['cache'], ['src'])
        self.assertEqual(report['commit'], run(['git', 'rev-parse', 'HEAD'], self.root).strip())
        self.assertEqual([e['path'] for e in report['evidence']], ['src/lib.rs'])
        self.assertIn('let original', report['evidence'][0]['text'])
        self.assertNotIn('UNSAVED', json.dumps(report))
        self.assertNotIn('UNTRACKED', json.dumps(report))
        self.assertNotIn('PRIVATE', json.dumps(report))
        self.assertEqual(report['evidence'][0]['start'], 1)

    def test_no_matches_does_not_call_model(self):
        report = retrieve(self.root, ['absent'], ['src'])
        with patch('local_inspect.subprocess.run') as invoke:
            result = analyze(report, 'Where is it?', 'unused')
        self.assertEqual(result['status'], 'not_found')
        invoke.assert_not_called()

    def test_citations_must_exist(self):
        report = retrieve(self.root, ['cache'], ['src'])
        with patch('local_inspect.subprocess.run') as invoke:
            invoke.return_value.stdout = '{"answer":"Cache found.","citations":["E99"]}'
            result = analyze(report, 'Where is cache?', 'unused')
            self.assertEqual(result['status'], 'unverified')
            invoke.return_value.stdout = '{"answer":"Cache found.","citations":["E1"]}'
            result = analyze(report, 'Where is cache?', 'unused')
            self.assertEqual(result['status'], 'cited_advice')
            self.assertEqual(invoke.call_args.args[0][1], '--direct')

    def test_plain_text_citations_allow_literal_source_quotes(self):
        report = retrieve(self.root, ['cache'], ['src'])
        with patch('local_inspect.subprocess.run') as invoke:
            invoke.return_value.stdout = 'The string is "cache" in the committed source. [E1]'
            result = analyze(report, 'Where is cache?', 'unused')
            self.assertEqual(result['status'], 'cited_advice')
            self.assertEqual(result['citations'], ['E1'])
            self.assertIn('"cache"', result['answer'])
            invoke.return_value.stdout = 'Cache. [E99]'
            self.assertEqual(analyze(report, 'Where is cache?', 'unused')['status'], 'unverified')
            invoke.return_value.stdout = 'Cache, with no evidence.'
            self.assertEqual(analyze(report, 'Where is cache?', 'unused')['status'], 'unverified')

    def test_rejects_paths_outside_repo(self):
        for path in ('../', '/tmp', ':(glob)**'):
            with self.assertRaises(ValueError):
                retrieve(self.root, ['cache'], [path])
