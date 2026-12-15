"""Render and execute the new launcher without changing existing pipelines."""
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


def render(enabled):
    args = ['helm', 'template', 'release-pipeline', 'pipelines/chart', '-n', 'devops',
            '-f', 'config/application-build/values.yaml', '--set', 'releaseLifecycle.triggers.credentials.create=false']
    if not enabled:
        args += ['--set', 'foundationCi.launcher.enabled=false']
    result = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, check=True)
    documents = [d for d in yaml.safe_load_all(result.stdout) if d]
    # Existing 3scale uses Helm map keys as a set; their JSON array order can vary.
    for doc in documents:
        if doc['kind'] == 'Pipeline':
            for task in doc.get('spec', {}).get('tasks', []):
                for step in task.get('taskSpec', {}).get('steps', []):
                    for entry in step.get('env', []):
                        if entry['name'] == 'ALLOWED_ENVIRONMENTS':
                            entry['value'] = json.dumps(sorted(json.loads(entry['value'])))
    return {(d['kind'], d['metadata']['name']): d for d in documents}


class LauncherTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.baseline = render(False)
        cls.enabled = render(True)
        cls.pipeline = cls.enabled[('Pipeline', 'application-helm-chart-publish')]['spec']
        cls.task = cls.pipeline['tasks'][0]['taskSpec']
        cls.step = cls.task['steps'][0]

    def test_existing_resources_including_3scale_are_identical(self):
        for key, resource in self.baseline.items():
            with self.subTest(resource=key):
                self.assertEqual(self.enabled[key], resource)
        self.assertEqual(set(self.enabled) - set(self.baseline), {
            ('Pipeline', 'application-helm-chart-publish'),
            ('Role', 'helm-chart-launcher'), ('RoleBinding', 'helm-chart-launcher')})
        self.assertEqual(self.enabled[('Role', 'helm-chart-launcher')]['rules'],
                         [{'apiGroups': ['tekton.dev'], 'resources': ['pipelineruns'], 'verbs': ['create']}])

    def launch(self, overrides=None, fail=False):
        self.requests = []
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / 'result'
            env = {e['name']: e['value'] for e in self.step['env']}
            env.update(SOURCE_URL='https://git.example.invalid/charts', SOURCE_REVISION='dev',
                       CHART_PATH='charts/example', CHART_VERSION='1.2.3', VALUES_FILE='', RUN_RESULT=str(output))
            env.update(overrides or {})
            real_run = subprocess.run
            def run(args, **kwargs):
                if args[0] == 'git':
                    return real_run(args, **kwargs)
                self.assertEqual(args, ['oc', '-n', 'devops', 'create', '-f', '-', '-o', 'jsonpath={.metadata.name}'])
                self.requests.append(json.loads(kwargs['input']))
                return subprocess.CompletedProcess(args, 1 if fail else 0, 'helm-chart-publish-abc12', '')
            with patch.dict(os.environ, env), patch.object(subprocess, 'run', side_effect=run), contextlib.redirect_stdout(io.StringIO()):
                exec(compile(self.step['script'], '<rendered-launcher>', 'exec'), {})
            self.assertEqual(output.read_text(), 'helm-chart-publish-abc12')

    def test_run_reuses_existing_worker_with_automatic_bindings(self):
        self.launch({'VALUES_FILE': 'envs/preprod/values.yaml'})
        self.assertNotIn('workspaces', self.pipeline)
        self.assertEqual({p['name'] for p in self.pipeline['params']},
                         {'source-url', 'source-revision', 'chart-path', 'chart-version', 'values-file'})
        child = self.requests[0]['spec']
        self.assertEqual(child['pipelineRef']['name'], 'application-foundation-ci')
        self.assertEqual(child['taskRunTemplate']['serviceAccountName'], 'pipeline')
        self.assertEqual(child['timeouts']['pipeline'], '30m0s')
        workspaces = {w['name']: w for w in child['workspaces']}
        self.assertEqual(workspaces['source']['volumeClaimTemplate']['spec']['resources']['requests']['storage'], '1Gi')
        for name in ('git-credentials', 'registry-auth'):
            self.assertEqual(workspaces[name]['secret']['secretName'], name)
        params = {p['name']: p['value'] for p in child['params']}
        self.assertEqual(params['values-file'], 'envs/preprod/values.yaml')
        self.assertNotIn('source-commit', params)
        self.assertNotIn('mode', params)

    def test_invalid_inputs_fail_before_creation(self):
        for invalid in ({'SOURCE_URL': 'https://user:secret@git.example.invalid/repo'},
                        {'SOURCE_URL': 'http://git.example.invalid/repo'}, {'SOURCE_REVISION': '--help'},
                        {'SOURCE_URL': 'https://git.example.invalid/$(id)'}, {'SOURCE_REVISION': 'dev$(id)'},
                        {'CHART_PATH': '../escape'}, {'VALUES_FILE': '/tmp/values'},
                        {'CHART_VERSION': '1.0'}, {'CHART_VERSION': '1.2.3;id'}):
            with self.subTest(invalid=invalid), self.assertRaises(SystemExit):
                self.launch(invalid)
            self.assertEqual(self.requests, [])

    def test_api_failure_does_not_report_success(self):
        with self.assertRaisesRegex(SystemExit, 'Could not create'):
            self.launch(fail=True)


if __name__ == '__main__':
    unittest.main()
