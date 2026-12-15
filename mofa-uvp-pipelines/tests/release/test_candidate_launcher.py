import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import yaml

ROOT = Path(__file__).resolve().parents[2]

class LauncherTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        text = subprocess.check_output(['helm', 'template', 'release-pipeline', 'pipelines/chart', '-n', 'devops',
                                       '-f', 'config/application-build/values.yaml', '--set', 'releaseLifecycle.triggers.credentials.create=false', '--set', 'releaseCandidate.enabled=true'], cwd=ROOT, text=True)
        documents = list(yaml.safe_load_all(text))
        pipeline = next(d for d in documents if d and d.get('kind') == 'Pipeline' and
                        d['metadata']['name'] == 'application-release-candidate')
        cls.resume_step = next(d for d in documents if d and d.get('kind') == 'Pipeline' and
                        d['metadata']['name'] == 'application-release-resume')['spec']['tasks'][0]['taskSpec']['steps'][0]
        cls.manual_step = next(d for d in documents if d and d.get('kind') == 'Pipeline' and
                               d['metadata']['name'] == 'application-release-run')['spec']['tasks'][0]['taskSpec']['steps'][0]
        cls.step = pipeline['spec']['tasks'][0]['taskSpec']['steps'][0]

    def test_one_input_creates_five_hour_worker_without_manual_bindings(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'result'
            env = {item['name']: item['value'] for item in self.step['env']}
            env.update(BASE_VERSION='2.0.0', RUN_ID='aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa', RESULT=str(output))
            requests = []
            def run(args, **kwargs):
                requests.append(json.loads(kwargs['input']))
                return subprocess.CompletedProcess(args, 0, kwargs['input'], '')
            with patch.dict(os.environ, env), patch.object(subprocess, 'run', side_effect=run), contextlib.redirect_stdout(io.StringIO()):
                exec(compile(self.step['script'], '<candidate-launcher>', 'exec'), {})
            spec = requests[0]['spec']
            self.assertEqual(spec['params'], [{'name': 'base-version', 'value': '2.0.0'}])
            self.assertEqual(spec['timeouts'], {'pipeline': '5h0m0s', 'tasks': '4h50m0s'})
            self.assertNotIn('workspaces', spec)
            self.assertEqual(spec['taskRunTemplate']['serviceAccountName'], 'pipeline')
            self.assertTrue(output.read_text().startswith('release-candidate-'))

    def test_release_version_launcher_selects_approval_worker(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'result'
            env = {item['name']: item['value'] for item in self.manual_step['env']}
            env.update(RELEASE_INPUT='2.0.0-rc.1', RUN_ID='aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa', RESULT=str(output))
            requests = []
            def run(args, **kwargs):
                requests.append(json.loads(kwargs['input']))
                return subprocess.CompletedProcess(args, 0, kwargs['input'], '')
            with patch.dict(os.environ, env), patch.object(subprocess, 'run', side_effect=run), contextlib.redirect_stdout(io.StringIO()):
                exec(compile(self.manual_step['script'], '<manual-launcher>', 'exec'), {})
            self.assertEqual(requests[0]['spec']['params'], [{'name':'release-version','value':'2.0.0-rc.1'}])
            self.assertTrue(output.read_text().startswith('release-run-'))

    def test_resume_launcher_passes_only_original_worker_name(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'result'
            env = {e['name']:e['value'] for e in self.resume_step['env']}
            original = 'release-candidate-aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa'
            env.update(RESUME_RUN=original,RUN_ID='bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb',RESULT=str(output))
            requests = []
            def run(args, **kwargs):
                requests.append(json.loads(kwargs['input']))
                return subprocess.CompletedProcess(args,0,kwargs['input'],'')
            with patch.dict(os.environ,env), patch.object(subprocess,'run',side_effect=run), contextlib.redirect_stdout(io.StringIO()):
                exec(compile(self.resume_step['script'],'<resume-launcher>','exec'),{})
            self.assertEqual(requests[0]['spec']['params'],[{'name':'resume-run','value':original}])
            self.assertEqual(requests[0]['spec']['pipelineRef']['name'],'application-release-candidate-workflow')
            self.assertTrue(output.read_text().startswith('release-resume-'))

    def test_invalid_business_version_never_creates_worker(self):
        with patch.dict(os.environ, {'BASE_VERSION': 'bad'}), patch.object(subprocess, 'run') as run:
            with self.assertRaises(SystemExit):
                exec(compile(self.step['script'], '<candidate-launcher>', 'exec'), {})
            run.assert_not_called()

if __name__ == '__main__':
    unittest.main()
