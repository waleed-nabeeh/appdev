"""Mocked Azure/OpenShift tests; no customer APIs or real credentials are used."""
import base64
import contextlib
import copy
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'pipelines/chart/files'))
import release_webhook as wh

PROJECT = '11111111-1111-1111-1111-111111111111'
REPO = '22222222-2222-2222-2222-222222222222'
SUB = '33333333-3333-3333-3333-333333333333'
URL = 'https://release-merge-webhook-devops.apps.example.test'
GIT = 'https://azure.invalid/MOFA/UnifiedVisaPlatform/_git/UnifiedVisa-Releases'


class SetupTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.auth = Path(self.temp.name) / 'authorization'
        self.auth.write_text('Basic ' + base64.b64encode(b'test-user:dummy-password').decode())
        self.config = {'repository': GIT, 'revision': 'ocp', 'apiVersion': '6.0'}
        self.state = {'subscriptions': [], 'calls': [], 'authInputs': ['basicAuthUsername', 'basicAuthPassword']}
        state = self.state
        class API:
            def __init__(self, git, version):
                self.base = 'https://azure.invalid/MOFA/UnifiedVisaPlatform/_apis/git/repositories/UnifiedVisa-Releases'
                self.api_version = version
            def call(self, method, path, body=None, query=None):
                state['calls'].append((method, path, copy.deepcopy(body)))
                if path == '':
                    return {'id': REPO, 'project': {'id': PROJECT}, 'remoteUrl': GIT}
                assert self.base == 'https://azure.invalid/MOFA/_apis/hooks'
                assert self.api_version == '6.0'
                if state.get('forbidden'):
                    raise ValueError('Azure release PR request failed with HTTP 403')
                if path == '/consumers/webHooks/actions/httpRequest':
                    return {'inputDescriptors': [{'id': name} for name in state['authInputs']]}
                if method == 'GET':
                    return {'value': copy.deepcopy(state['subscriptions'])}
                assert method in ('POST', 'PUT')
                result = {**copy.deepcopy(body), 'id': body.get('id', SUB)}
                if method == 'POST':
                    state['subscriptions'].append(result)
                else:
                    index = next(i for i,s in enumerate(state['subscriptions']) if s['id']==body['id'])
                    state['subscriptions'][index] = result
                if state.get('normalizedBranch'):
                    result['publisherInputs']['branch'] = 'refs/heads/ocp'
                if state.pop('lostResponse', False):
                    raise ValueError('Azure release PR request failed; check endpoint, CA trust and API access')
                return result
        self.API = API
        self.route_patch = patch.object(wh, 'route_url', return_value=URL)
        self.route_patch.start()
        self.addCleanup(self.route_patch.stop)
        self.transport_patch = patch.object(wh.rp, 'transport', return_value=SimpleNamespace(url=GIT))
        self.transport_patch.start()
        self.addCleanup(self.transport_patch.stop)

    def setup(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            result = wh.setup(self.config, 'devops', self.auth, self.API)
        self.assertNotIn('dummy-password', output.getvalue())
        self.assertNotIn('Basic ', output.getvalue())
        return result

    def writes(self):
        return [c for c in self.state['calls'] if c[0] in ('POST','PUT')]

    def test_create_then_reuse_and_refresh_credentials_without_duplicate(self):
        self.assertEqual(self.setup(), SUB)
        subscription = self.state['subscriptions'][0]
        self.assertEqual(subscription['publisherInputs'], {'projectId':PROJECT,'repository':REPO,
                         'branch':'ocp','notificationType':'StatusUpdateNotification'})
        self.assertEqual(subscription['consumerInputs']['resourceDetailsToSend'], 'all')
        self.assertEqual(subscription['consumerInputs']['acceptUntrustedCerts'], 'false')
        self.assertEqual(subscription['consumerInputs']['basicAuthPassword'], 'dummy-password')
        self.assertEqual(subscription['eventType'], 'git.pullrequest.updated')
        subscription['consumerInputs']['basicAuthPassword'] = '********'
        subscription['status'] = 'disabledByUser'
        self.assertEqual(self.setup(), SUB)
        self.assertEqual(len(self.state['subscriptions']), 1)
        self.assertEqual([c[0] for c in self.writes()], ['POST','PUT'])
        self.assertEqual(self.state['subscriptions'][0]['status'], 'enabled')
        self.assertEqual(self.state['subscriptions'][0]['consumerInputs']['basicAuthPassword'], 'dummy-password')

    def test_combined_credentials_supported_when_advertised_by_server(self):
        self.state['authInputs'] = ['basicAuthCredentials']
        self.setup()
        self.assertEqual(self.writes()[0][2]['consumerInputs']['basicAuthCredentials'], 'test-user:dummy-password')

    def test_unknown_auth_contract_rejected_before_write(self):
        self.state['authInputs'] = []
        with self.assertRaisesRegex(ValueError, 'does not advertise'):
            self.setup()
        self.assertEqual(self.writes(), [])

    def test_azure_permission_failure_is_actionable_and_does_not_create_pr(self):
        self.state['forbidden'] = True
        with self.assertRaisesRegex(ValueError, 'HTTP 403.*View/Create/Edit') as error:
            self.setup()
        self.assertNotIn('dummy-password', str(error.exception))
        self.assertEqual(self.writes(), [])

    def test_ambiguous_or_broad_existing_hook_not_changed(self):
        self.setup()
        existing = copy.deepcopy(self.state['subscriptions'][0])
        self.state['subscriptions'].append(copy.deepcopy(existing))
        count = len(self.writes())
        with self.assertRaisesRegex(ValueError, 'Multiple Azure subscriptions'):
            self.setup()
        self.assertEqual(len(self.writes()), count)
        self.state['subscriptions'] = [existing]
        existing['publisherInputs']['branch'] = 'master'
        with self.assertRaisesRegex(ValueError, 'different repository/branch'):
            self.setup()
        self.assertEqual(len(self.writes()), count)

    def test_unrelated_backend_hook_is_not_modified(self):
        self.setup()
        existing = self.state['subscriptions'][0]
        existing['id'] = '44444444-4444-4444-4444-444444444444'
        existing['consumerInputs']['url'] = 'https://backend.apps.example.test'
        previous = copy.deepcopy(existing)
        self.setup()
        self.assertEqual(self.state['subscriptions'][0], previous)
        self.assertEqual(len(self.state['subscriptions']), 2)

    def test_lost_create_response_retries_by_reusing_created_hook(self):
        self.state['lostResponse'] = True
        with self.assertRaises(ValueError):
            self.setup()
        self.setup()
        self.assertEqual(len(self.state['subscriptions']), 1)
        self.assertEqual([c[0] for c in self.writes()], ['POST','PUT'])

    def test_normalized_branch_response_supported(self):
        self.state['normalizedBranch'] = True
        self.setup()
        self.setup()
        self.assertEqual(len(self.state['subscriptions']), 1)

    def test_invalid_secret_or_wrong_branch_rejected_before_write(self):
        for header in ('', 'Bearer invalid', 'Basic invalid', 'Basic '+base64.b64encode(b'u:').decode()):
            self.auth.write_text(header)
            with self.assertRaises(ValueError):
                self.setup()
        self.config['revision'] = 'master'
        with self.assertRaisesRegex(ValueError, 'restricted to ocp'):
            self.setup()
        self.assertEqual(self.writes(), [])


class RouteTest(unittest.TestCase):
    def test_live_route_is_used_only_after_admission_and_expected_listener_validation(self):
        route = {'spec': {'host':'release.apps.example.test','tls':{'termination':'edge'},
                         'to':{'name':'el-release-merge'}},
                 'status': {'ingress':[{'host':'release.apps.example.test',
                            'conditions':[{'type':'Admitted','status':'True'}]}]}}
        def read(args, **kwargs):
            self.assertEqual(args, ['oc','-n','devops','get','route','release-merge-webhook','-o','json'])
            return subprocess.CompletedProcess(args, 0, json.dumps(route), '')
        with patch.object(wh.subprocess, 'run', side_effect=read):
            self.assertEqual(wh.route_url('devops'), 'https://release.apps.example.test')
            route['status']['ingress'][0]['conditions'][0]['status'] = 'False'
            with self.assertRaisesRegex(ValueError, 'not admitted'):
                wh.route_url('devops')
            route['spec']['to']['name'] = 'unrelated'
            with self.assertRaisesRegex(ValueError, 'differs'):
                wh.route_url('devops')
