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
    def __init__(self, failed=False, wrong=False, foundation=None):
        self.objects = {}
        self.failed, self.wrong = failed, wrong
        self.foundation = foundation
    def create(self, resource):
        name = resource['metadata']['name']
        if name not in self.objects:
            run = copy.deepcopy(resource)
            params = {p['name']: p['value'] for p in resource['spec']['params']}
            is_foundation = run['spec']['pipelineRef']['name'] == 'application-3scale-run'
            run['metadata']['uid'] = '33333333-3333-3333-3333-333333333333' if is_foundation else EXEC
            if is_foundation:
                values = self.foundation(run) if self.foundation and not self.failed else {}
                if self.wrong:
                    values['chart-digest'] = 'sha256:'+'f'*64
            else:
                values = {'services':params['services'],
                    'source-commit':'f'*40 if self.wrong else params['gitops-commit'],
                    'gitops-commit':'b'*40,'deployment-status':'gitops-updated'}
            run['status'] = {'conditions':[{'type':'Succeeded','status':'False' if self.failed else 'True'}],
                             'results':[{'name':k,'value':v} for k,v in values.items()]}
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
        self.config['promotion']['foundation'] = {'reuseEnvironment':'preprod','repository':self.f.urls['gitops'],
            'branch':'ocp-preprod','directory':'envs/preprod'}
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

    def cluster(self, **kwargs):
        def component(run):
            params = {p['name']:p['value'] for p in run['spec']['params']}
            self.assertEqual(params['environment'],'prod')
            return promotion.run_foundation(self.config,params['source-release-version'],run['metadata']['uid'],
                run['metadata']['name'],params['release-version'],params['execution-id'],self.API)
        return Cluster(foundation=component, **kwargs)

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
        cluster = self.cluster()
        record = life.execute_version(self.config, proposed['release-version'], EXEC, 'prod-executor', cluster, self.API)
        self.assertEqual(record['environment'], 'prod')
        self.assertEqual(record['sourceRelease'], '2.0.0-rc.1')
        self.assertEqual(record['deploymentHealth'], 'not-checked-argo-disabled')
        self.assertEqual(len(cluster.objects), 3)
        for child in cluster.objects.values():
            if child['spec']['pipelineRef']['name'] == 'application-3scale-run':
                continue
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
                life.execute(self.config, 43, EXEC, 'prod-executor', self.cluster(failed=failed, wrong=not failed), self.API)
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
        cluster = self.cluster()
        with self.assertRaisesRegex(ValueError, 'independent approving'):
            life.execute(self.config, 43, EXEC, 'prod-executor', cluster, self.API)
        self.assertEqual(cluster.objects, {})

    def test_prod_foundation_mapping_is_pinned_and_mismatch_fails_before_children(self):
        proposed = self.propose()
        manifest, _, _, store = life.approved(self.config, 43, self.API)
        target = manifest['promotion']['foundationTarget']
        self.assertEqual(target['branch'], 'ocp-preprod')
        self.assertEqual(target['directory'], 'envs/preprod')
        self.config['promotion']['foundation'] = {**target, 'branch':'unexpected-prod'}
        cluster = self.cluster()
        with self.assertRaisesRegex(ValueError, 'target mapping changed'):
            life.execute(self.config, 43, EXEC, 'prod-executor', cluster, self.API)
        self.assertEqual(cluster.objects, {})

    def separate_prod_target(self):
        gitops = self.f.gitops
        self.f.git(gitops,'checkout','-b','prod')
        directory = gitops / 'envs/prod'
        directory.mkdir(parents=True)
        for name in ('values.yaml','openapi.yaml','vault-inventory.yaml'):
            (directory/name).write_text(yaml.safe_dump({'environment':'prod','preserve':name}))
        app = {'apiVersion':'argoproj.io/v1alpha1','kind':'Application',
            'metadata':{'name':'mofa-3scale-prod','namespace':'visa-argocd'},
            'spec':{'project':'production','destination':{'server':'https://prod.invalid','namespace':'prod-3scale'},
                'source':{'repoURL':self.f.urls['gitops'],'targetRevision':'prod','path':'charts/threescale-crs',
                    'helm':{'releaseName':'mofa-3scale-prod','valueFiles':['../../envs/prod/values.yaml','../../envs/prod/openapi.yaml']}},
                'syncPolicy':{'syncOptions':['PruneLast=true']}}}
        path = gitops / 'applications/3scale-prod.yaml'
        path.parent.mkdir()
        path.write_text(yaml.safe_dump(app))
        self.f.git(gitops,'add','.')
        self.f.git(gitops,'commit','-qm','existing production configuration')
        self.config['promotion']['foundation'] = {'reuseEnvironment':'','repository':self.f.urls['gitops'],
            'branch':'prod','directory':'envs/prod','applicationFile':'applications/3scale-prod.yaml'}
        return directory, path, app

    def test_separate_prod_promotes_chart_only_preserving_values_and_preprod_branch(self):
        directory, path, app = self.separate_prod_target()
        original = {p.name:p.read_bytes() for p in directory.iterdir()}
        preprod = self.f.git(self.f.gitops,'rev-parse','ocp-preprod')
        proposed = self.propose()
        record = life.execute(self.config,43,EXEC,'prod-executor',self.cluster(),self.API)
        current = yaml.safe_load(path.read_text())
        self.assertEqual(current['spec']['destination'],app['spec']['destination'])
        self.assertEqual(current['spec']['project'],app['spec']['project'])
        self.assertEqual(current['spec']['syncPolicy'],app['spec']['syncPolicy'])
        self.assertEqual(current['spec']['sources'][0]['chart'],'threescale-crs')
        self.assertEqual(current['spec']['sources'][0]['targetRevision'],'1.2.3')
        self.assertEqual(current['spec']['sources'][1]['targetRevision'],'prod')
        self.assertEqual({p.name:p.read_bytes() for p in directory.iterdir()},original)
        self.assertEqual(self.f.git(self.f.gitops,'rev-parse','ocp-preprod'),preprod)
        foundation = next(c for c in record['changes'] if c['type']=='application-foundation')
        self.assertEqual(foundation['promotionStatus'],'gitops-updated')
        self.assertEqual(foundation['promotion']['target']['branch'],'prod')
        self.assertEqual(life.execute(self.config,43,EXEC,'prod-executor',self.cluster(),self.API),record)

    def test_prod_values_drift_blocks_all_child_launches(self):
        directory, _, _ = self.separate_prod_target()
        self.propose()
        (directory/'values.yaml').write_text('changed: true')
        self.f.git(self.f.gitops,'add','.')
        self.f.git(self.f.gitops,'commit','-qm','changed production inputs')
        cluster = self.cluster()
        with self.assertRaisesRegex(ValueError,'PROD environment values changed'):
            life.execute(self.config,43,EXEC,'prod-executor',cluster,self.API)
        self.assertEqual(cluster.objects,{})

    def test_prod_push_receipt_interruption_recovers_without_second_commit(self):
        self.separate_prod_target()
        self.config['promotion']['foundation']['applicationFile'] = ''
        self.propose()
        manifest, _, _, store = life.approved(self.config,43,self.API)
        original = store.write
        def interrupt(records):
            if any(k.startswith('foundation-promotions/') for k in records):
                raise ValueError('interrupted after production push')
            return original(records)
        with patch.object(store,'write',side_effect=interrupt), self.assertRaisesRegex(ValueError,'interrupted'):
            promotion.promote_foundation(self.config,manifest,store,EXEC)
        head = self.f.git(self.f.gitops,'rev-parse','prod')
        receipt = promotion.promote_foundation(self.config,manifest,store,EXEC)
        self.assertEqual(receipt['gitopsCommit'],head)
        self.assertEqual(self.f.git(self.f.gitops,'rev-parse','prod'),head)

    def test_separate_prod_requires_application_before_preparing_a_pr(self):
        _, path, _ = self.separate_prod_target()
        self.f.git(self.f.gitops,'rm',str(path.relative_to(self.f.gitops)))
        self.f.git(self.f.gitops,'commit','-qm','missing production Application')
        with self.assertRaisesRegex(ValueError,'Existing PROD Argo Application'):
            promotion.prepare(self.prod_config,'2.0.0-rc.1',PLAN,self.API)
        self.assertIsNone(self.store().request(PLAN))

    def test_real_sized_prod_openapi_can_be_prepared_and_remains_unchanged(self):
        directory, _, _ = self.separate_prod_target()
        path = directory / 'openapi.yaml'
        content = 'openapi: "' + 'x' * 4249491 + '"\n'
        path.write_text(content)
        self.f.git(self.f.gitops,'add','.')
        self.f.git(self.f.gitops,'commit','-qm','real-sized production OpenAPI')
        with self.assertRaisesRegex(ValueError,'1 MiB size limit'):
            rp.read_yaml(path)
        proposal = self.propose()
        self.assertTrue(proposal['pull-request-id'])
        self.assertEqual(path.read_text(), content)
        with self.assertRaisesRegex(ValueError,'missing or unsafe'):
            rp.read_yaml(directory/'absent.yaml')
        oversized = directory/'oversized.yaml'
        with oversized.open('wb') as stream:
            stream.truncate(16 * 1024 * 1024 + 1)
        with self.assertRaisesRegex(ValueError,'16 MiB size limit'):
            rp.read_yaml(oversized,label='Existing PROD openapi.yaml',max_bytes=16 * 1024 * 1024)

    def test_external_prod_deployment_needs_no_argo_file_and_records_exact_handoff(self):
        directory, path, _ = self.separate_prod_target()
        self.f.git(self.f.gitops,'rm',str(path.relative_to(self.f.gitops)))
        self.f.git(self.f.gitops,'commit','-qm','external Argo ownership')
        self.config['promotion']['foundation']['applicationFile'] = ''
        before = self.f.git(self.f.gitops,'rev-parse','prod')
        self.propose()
        record = life.execute(self.config,43,EXEC,'prod-executor',self.cluster(),self.API)
        foundation = next(c for c in record['changes'] if c['type']=='application-foundation')
        self.assertEqual(foundation['promotionStatus'],'promoted')
        self.assertEqual(foundation['promotion']['chartDigest'],foundation['chartDigest'])
        after = self.f.git(self.f.gitops,'rev-parse','prod')
        self.assertNotEqual(after,before)
        self.assertEqual(foundation['promotion']['gitopsCommit'],after)
        self.assertEqual(self.f.git(self.f.gitops,'diff','--name-only',before,after),'envs/prod/chart-reference.yaml')
        reference = yaml.safe_load((directory/'chart-reference.yaml').read_text())
        self.assertEqual(reference['version'],foundation['chartVersion'])
        self.assertEqual(reference['digest'],foundation['chartDigest'])
        self.assertEqual(reference['valuesFiles'],['envs/prod/values.yaml','envs/prod/openapi.yaml'])
        self.assertFalse(path.exists())
        self.assertNotIn('applicationHash',foundation['promotion']['target'])
        self.assertNotIn('externalDeployments',record)

    def test_standalone_prod_uses_same_promotion_without_running_applications(self):
        directory, path, _ = self.separate_prod_target()
        self.config['promotion']['foundation']['applicationFile'] = ''
        before = self.f.git(self.f.gitops,'rev-parse','prod')
        result = promotion.run_foundation(self.config,'2.0.0-rc.1',EXEC,'standalone-prod',api_factory=self.API)
        self.assertEqual(result['status'],'promoted')
        after = self.f.git(self.f.gitops,'rev-parse','prod')
        self.assertNotEqual(after,before)
        self.assertEqual(promotion.run_foundation(self.config,'2.0.0-rc.1',EXEC,'standalone-prod',api_factory=self.API),result)
        self.assertEqual(self.f.git(self.f.gitops,'rev-parse','prod'),after)
        self.assertIn('source',yaml.safe_load(path.read_text())['spec'])
        proof = self.store().read(result['validation-record'].removeprefix('releases/'))
        self.assertEqual(proof['sourceRelease'],'2.0.0-rc.1')
        self.assertEqual(proof['releaseVersion'],'')
        self.assertEqual(proof['receipt']['target']['branch'],'prod')

    def test_prod_component_requires_parent_claim_before_release_operations(self):
        proposed = self.propose()
        with self.assertRaisesRegex(ValueError,'execution claim is missing'):
            promotion.run_foundation(self.config,'2.0.0-rc.1',EXEC,'unclaimed',proposed['release-version'],EXEC,self.API)

    def test_release_rejects_wrong_prod_component_digest_or_validation_record(self):
        proposed = self.propose()
        for field, value in [('chart-digest','sha256:'+'f'*64),('validation-record','releases/component-runs/3scale/prod/wrong.yaml')]:
            cluster = self.cluster()
            original = cluster.foundation
            def component(run):
                result = original(run)
                result[field] = value
                return result
            cluster.foundation = component
            with self.subTest(field=field), self.assertRaisesRegex(ValueError,'3scale PROD worker'):
                life.execute(self.config,43,EXEC,'prod-executor',cluster,self.API)
            self.assertIsNone(self.store().read('executions/'+proposed['release-version']+'/prod.yaml'))

    def test_standalone_prod_without_release_promotes_recorded_preprod_artifact(self):
        directory, path, _ = self.separate_prod_target()
        self.config['promotion']['foundation']['applicationFile'] = ''
        before = self.f.git(self.f.gitops,'rev-parse','prod')
        (self.f.source/'new-code.txt').write_text('unpublished source changes')
        self.f.git(self.f.source,'add','.')
        self.f.git(self.f.source,'commit','-qm','new source after publication')
        def no_release_api(*args, **kwargs):
            raise AssertionError('Independent promotion must not query the Release repository API')
        result = promotion.run_foundation(self.config,'',EXEC,'standalone-current',api_factory=no_release_api)
        self.assertEqual(result['status'],'promoted')
        self.assertEqual(result['source-release-version'],'')
        self.assertNotEqual(self.f.git(self.f.gitops,'rev-parse','prod'),before)
        self.assertEqual(yaml.safe_load((directory/'chart-reference.yaml').read_text())['digest'],result['chart-digest'])
        self.assertIn('source',yaml.safe_load(path.read_text())['spec'])
        record = self.store().read(result['validation-record'].removeprefix('releases/'))
        self.assertEqual(record['sourceConfiguration']['branch'],'ocp-preprod')
        self.assertEqual(record['receipt']['chartDigest'],self.preprod['changes'][0]['chartDigest'])

    def test_concurrent_chart_reference_edit_blocks_children_and_is_preserved(self):
        directory, _, _ = self.separate_prod_target()
        self.config['promotion']['foundation']['applicationFile'] = ''
        self.propose()
        reference = directory/'chart-reference.yaml'
        reference.write_text('operator-change: true\n')
        self.f.git(self.f.gitops,'add','.')
        self.f.git(self.f.gitops,'commit','-qm','concurrent chart reference')
        cluster = self.cluster()
        with self.assertRaisesRegex(ValueError,'PROD GitOps moved'):
            life.execute(self.config,43,EXEC,'prod-executor',cluster,self.API)
        self.assertEqual(cluster.objects,{})
        self.assertEqual(reference.read_text(),'operator-change: true\n')

    def test_older_pending_approval_promotes_reference_with_pinned_base_commit(self):
        directory, _, _ = self.separate_prod_target()
        self.config['promotion']['foundation']['applicationFile'] = ''
        original = promotion.foundation_target
        def older_snapshot(config, changes):
            target = original(config,changes)
            target.pop('chartReferenceFile',None)
            target.pop('chartReferenceHash',None)
            return target
        with patch.object(promotion,'foundation_target',side_effect=older_snapshot):
            self.propose()
        record = life.execute(self.config,43,EXEC,'prod-executor',self.cluster(),self.API)
        change = next(c for c in record['changes'] if c['type']=='application-foundation')
        self.assertEqual(change['promotionStatus'],'promoted')
        self.assertEqual(yaml.safe_load((directory/'chart-reference.yaml').read_text())['digest'],change['chartDigest'])

    def test_missing_prod_mapping_does_not_fall_back_to_preprod(self):
        del self.config['promotion']['foundation']
        with self.assertRaisesRegex(ValueError, 'no implicit preprod fallback'):
            promotion.prepare(self.prod_config,'2.0.0-rc.1',PLAN,self.API)
        self.assertIsNone(self.store().request(PLAN))

    def test_preprod_inputs_and_prod_are_separate(self):
        self.assertEqual(life.target_environment(self.config, 'preprod'), 'preprod')
        self.assertEqual(life.target_environment(self.config, 'prod'), 'prod')
        with self.assertRaisesRegex(ValueError, 'DR'):
            life.target_environment(self.config, 'dr')
        with self.assertRaises(ValueError):
            promotion.prepare(self.prod_config, '../bad', PLAN, self.API)


if __name__ == '__main__':
    unittest.main()
