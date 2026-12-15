"""PROD approval and pinned promotion tests with real local Git and mocked cluster/Azure."""
import copy
import unittest
import yaml
from unittest.mock import patch
import test_lifecycle as lifecycle_tests
import test_candidate as candidate_tests
import release_lifecycle as life
import release_promotion as promotion
import release_prepare as rp
from foundation_versioning import fingerprint

PLAN = '11111111-1111-1111-1111-111111111111'
EXEC = '22222222-2222-2222-2222-222222222222'


class Cluster:
    namespace = 'devops'
    def __init__(self, failed=False, wrong=False):
        self.objects = {}
        self.failed, self.wrong = failed, wrong
    def create(self, resource):
        name = resource['metadata']['name']
        if name not in self.objects:
            run = copy.deepcopy(resource)
            params = {p['name']: p['value'] for p in resource['spec']['params']}
            run['metadata']['uid'] = EXEC
            run['status'] = {'conditions': [{'type':'Succeeded', 'status':'False' if self.failed else 'True'}],
                'results': [{'name': k, 'value': v} for k,v in {'services':params['services'],
                    'source-commit': 'f'*40 if self.wrong else params['gitops-commit'],
                    'gitops-commit': 'b'*40, 'deployment-status':'gitops-updated'}.items()]}
            self.objects[name] = run
        return self.objects[name]
    def get(self, kind, name):
        return self.objects.get(name)


class PromotionTest(unittest.TestCase):
    def setUp(self):
        self.l = lifecycle_tests.LifecycleTest()
        self.l.setUp()
        self.addCleanup(self.l.doCleanups)
        self.f, self.config = self.l.f, self.l.config
        self.l.fixture.record_applications()
        repo = self.f.remotes[self.f.urls['versioning']]
        for scope, uid in [('backend', candidate_tests.BACK), ('frontend', candidate_tests.FRONT)]:
            path = repo / ('environments/preprod/runs/preprod/'+scope+'-'+uid+'.yaml')
            record = yaml.safe_load(path.read_text())
            record['sourceRevision'] = 'release/2.0.0-rc.1'
            path.write_text(yaml.safe_dump(record))
        self.f.git(repo, 'add', '.')
        self.f.git(repo, 'commit', '-qm', 'release build evidence')
        def foundation(c, m):
            return [x for x in m['changes'] if x['type'] == 'application-foundation']
        self.guard = patch.object(life, 'foundation_preflight', side_effect=foundation)
        self.guard.start()
        self.addCleanup(self.guard.stop)
        cluster = candidate_tests.Cluster(self.l.fixture.saved, self.l.fixture.foundation)
        self.preprod = life.execute(self.config, 42, lifecycle_tests.EXEC, 'preprod', cluster, self.l.API)
        self.config['promotion'] = {'enabled': True, 'applications': {scope: {
            'repository': self.f.urls['gitops'], 'branch':'production', 'file':'production/'+scope+'.yaml',
            'sourceRevision':'ocp-preprod', 'sourceFile':scope+'.yaml', 'applicationPrefix':'prod-'} for scope in ('backend','frontend')}}
        owner = self
        class API(self.l.API):
            def call(self, method, path, body=None, query=None):
                if path == '/pullrequests':
                    return {'value': [copy.deepcopy(owner.l.pr)]}
                return super().call(method, path, body, query)
            def proposal(self, *args):
                return 43
        self.API = API
        self.prod_config = {**self.config, 'environment': 'prod'}

    def propose(self):
        result = promotion.prepare(self.prod_config, '2.0.0-rc.1', PLAN, self.API)
        self.f.git(self.f.release, 'merge', '--no-ff', 'release/proposals/'+PLAN, '-m', 'approved production')
        self.l.pr.update(pullRequestId=43, sourceRefName='refs/heads/release/proposals/'+PLAN,
                         lastMergeSourceCommit={'commitId': result['manifest-commit']},
                         lastMergeCommit={'commitId': self.f.git(self.f.release, 'rev-parse', 'HEAD')})
        return result

    def store(self):
        return self.f.local_catalog({**self.config['foundationVersioning'], 'directory':'releases'}, self.f.original_release_class)

    def test_prepare_and_merged_prod_use_exact_preprod_artifacts_without_builds(self):
        proposed = self.propose()
        self.assertRegex(proposed['release-version'], r'^2\.0\.0-\d{4}-\d{2}-\d{2}$')
        cluster = Cluster()
        record = life.execute_version(self.config, proposed['release-version'], EXEC, 'prod-executor', cluster, self.API)
        self.assertEqual(record['environment'], 'prod')
        self.assertEqual(record['sourceRelease'], '2.0.0-rc.1')
        self.assertEqual(record['deploymentHealth'], 'not-checked-argo-disabled')
        self.assertEqual(len(cluster.objects), 2)
        for child in cluster.objects.values():
            self.assertTrue(child['spec']['pipelineRef']['name'].endswith('-promotion'))
            params = {p['name']:p['value'] for p in child['spec']['params']}
            self.assertEqual(params['sync-argocd'], 'false')
            self.assertEqual(params['approved-digests'], 'sha256:'+'e'*64)
            self.assertIn('=1.0.0-rc.5', params['approved-images'])
            self.assertEqual(params['gitops-commit'], self.preprod['changes'][-1]['configuration']['commit'])
        self.assertEqual(life.execute_version(self.config, proposed['release-version'], EXEC, 'prod-executor', cluster, self.API), record)
        self.assertEqual(self.store().read('executions/'+proposed['release-version']+'/prod.yaml'), record)

    def test_incomplete_preprod_cannot_be_prepared(self):
        with patch.object(life, 'version_approval', return_value=('42', self.l.manifest())), \
             patch.object(life, 'approved', return_value=(self.l.manifest(), {}, self.preprod['approval'], type('Store', (), {'read':lambda *_:None})())):
            with self.assertRaisesRegex(ValueError, 'not completed successfully'):
                promotion.prepare(self.prod_config, '2.0.0-rc.1', PLAN, self.API)
        self.assertIsNone(self.store().request(PLAN))

    def test_wrong_source_result_or_failed_child_cannot_record_production_success(self):
        proposed = self.propose()
        for failed in (True, False):
            with self.subTest(failed=failed), self.assertRaises(ValueError):
                life.execute(self.config, 43, EXEC, 'prod-executor', Cluster(failed=failed, wrong=not failed), self.API)
        self.assertIsNone(self.store().read('executions/'+proposed['release-version']+'/prod.yaml'))

    def test_changed_targets_or_artifacts_rejected_before_child_launch(self):
        self.propose()
        manifest, _, _, store = life.approved(self.config, 43, self.API)
        for kind in ('image', 'target', 'source'):
            changed = copy.deepcopy(manifest)
            if kind == 'image':
                changed['changes'][1]['imageDigest'] = 'sha256:'+'f'*64
            elif kind == 'target':
                changed['changes'][1]['promotionTarget']['branch'] = 'wrong'
            else:
                changed['promotion']['preprodExecutionHash'] = 'f'*64
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                promotion.validate(self.config, changed, store)

    def test_independent_prod_approval_required(self):
        self.propose()
        self.l.pr['reviewers'] = []
        cluster = Cluster()
        with self.assertRaisesRegex(ValueError, 'independent approving'):
            life.execute(self.config, 43, EXEC, 'prod-executor', cluster, self.API)
        self.assertEqual(cluster.objects, {})

    def test_preprod_inputs_and_prod_are_separate(self):
        self.assertEqual(life.target_environment(self.config, 'preprod'), 'preprod')
        self.assertEqual(life.target_environment(self.config, 'prod'), 'prod')
        with self.assertRaisesRegex(ValueError, 'DR'):
            life.target_environment(self.config, 'dr')
        with self.assertRaises(ValueError):
            promotion.prepare(self.prod_config, '../bad', PLAN, self.API)


if __name__ == '__main__':
    unittest.main()
