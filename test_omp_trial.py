import json
import os
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from omp_trial import OMP_TIMEOUT_SECONDS, invoke, validate


class AnalysisRoute(unittest.TestCase):
    @patch.dict(os.environ, {'PATH': '/bin', 'OPENAI_API_KEY': 'sample-secret',
                             'OPENAI_BASE_URL': 'https://example.org/v1/',
                             'A1_API_KEY': 'obsolete'}, clear=True)
    @patch('omp_trial.shutil.which', return_value='/bin/omp')
    def test_render_analysis_endpoint_without_writing_key(self, which):
        def run(args, **kwargs):
            env = kwargs['env']
            text = (Path(env['PI_CODING_AGENT_DIR']) / 'models.yml').read_text()
            self.assertIn('baseUrl: "https://example.org/v1"', text)
            self.assertIn('apiKey: OMP_RESEARCH_KEY', text)
            self.assertNotIn('sample-secret', text)
            self.assertNotIn('a1.ci', text)
            self.assertEqual(env['OMP_RESEARCH_KEY'], 'sample-secret')
            self.assertNotIn('A1_API_KEY', env)
            self.assertIn('analysis/gpt-6.2-sol', args)
            self.assertIn('--no-tools', args)
            self.assertIn(f'--max-time={OMP_TIMEOUT_SECONDS}', args)
            self.assertGreater(kwargs['timeout'], OMP_TIMEOUT_SECONDS)
            msg = dict(role='assistant', provider='analysis', model='gpt-6.2-sol',
                       stopReason='stop', content=[dict(type='text', text='{"ok":true}')])
            return subprocess.CompletedProcess(args, 0, json.dumps(dict(type='message_end', message=msg)))

        with patch('omp_trial.subprocess.run', side_effect=run):
            self.assertTrue(invoke('test')[0]['ok'])

    @patch.dict(os.environ, {'PATH': '/bin', 'OPENAI_API_KEY': 'example',
                             'OPENAI_BASE_URL': 'https://example.org/v1'}, clear=True)
    @patch('omp_trial.shutil.which', return_value='/bin/omp')
    def test_search_tool_error_as_text_and_multiturn_usage(self, which):
        def turn(reason, inp, out):
            msg = dict(role='assistant', provider='analysis', model='gpt-6.2-sol',
                       stopReason=reason, usage={'input': inp, 'output': out},
                       content=[dict(type='text', text='{"status":"search_failed","leads":[]}')])
            return dict(type='message_end', message=msg)
        error = dict(type='tool_execution_end', toolName='web_search', isError=False,
                     result={'content': [{'type':'text','text':'Error: All web search providers failed: ...'}]})
        stream = '\n'.join(map(json.dumps, [turn('toolUse', 890, 184), error, turn('stop', 1198, 142)]))
        with patch('omp_trial.subprocess.run', return_value=subprocess.CompletedProcess([], 0, stream)) as run:
            data, usage = invoke('blind', search=True)
        args = run.call_args.args[0]
        self.assertIn('--tools=web_search', args)
        self.assertNotIn('--no-tools', args)
        self.assertEqual((usage['turns'], usage['input_tokens'], usage['output_tokens']), (2, 2088, 326))
        self.assertEqual((usage['searches'], usage['search_errors']), (1, 1))
        self.assertEqual(data['leads'], [])

    @patch.dict(os.environ, {'A1_API_KEY': 'obsolete'}, clear=True)
    @patch('omp_trial.subprocess.run')
    def test_invalid_settings_never_launch_omp(self, run):
        for url in ('', 'http://example.org', 'https://user:pw@example.org',
                    'https://example.org/v1?key=x', 'https://example.org:bad'):
            os.environ['OPENAI_BASE_URL'] = url
            with self.assertRaises(ValueError):
                invoke('test')
        os.environ['OPENAI_BASE_URL'] = 'https://example.org/v1'
        with self.assertRaisesRegex(RuntimeError, 'OPENAI_API_KEY'):
            invoke('test')
        run.assert_not_called()


class TrialValidation(unittest.TestCase):
    def setUp(self):
        self.records = [dict(id=1, exchange='Example', body='Period: 2 Dec – 12 Dec 2026')]
        self.group = dict(ids=[1], type='futures', name='Challenge', reason='test',
                          start='2026-12-02', end='2026-12-12', date_quote='2 Dec – 12 Dec 2026',
                          region='unknown', quote='')

    def check_group(self, **edits):
        return validate({'groups': [self.group | edits]}, self.records)['groups'][0]

    def test_ended_by_explicit_period(self):
        result = self.check_group()
        self.assertEqual((result['status'], result['date_source'], result['warnings']), ('ended', 1, []))

    def test_no_end_is_not_ongoing(self):
        self.assertEqual(self.check_group(end=None)['status'], 'unknown')

    def test_unsupported_quotes(self):
        result = self.check_group(date_quote='2 Dec to 12 Dec 2026', region='ru_only', quote='Russia only')
        self.assertEqual(result['status'], 'unknown')
        self.assertEqual(len(result['warnings']), 2)

    def test_invalid_period(self):
        result = self.check_group(start='2026-12-12', end='2026-12-02')
        self.assertEqual(result['status'], 'unknown')
        self.assertTrue(result['warnings'])

    def test_missing_or_duplicate_id(self):
        for groups in ([], [self.group, self.group]):
            with self.assertRaises(ValueError):
                validate({'groups': groups}, self.records)

    def test_cannot_merge_exchanges(self):
        self.records.append(dict(id=2, exchange='Other', body='Different campaign'))
        with self.assertRaises(ValueError):
            self.check_group(ids=[1, 2])


if __name__ == '__main__':
    unittest.main()
