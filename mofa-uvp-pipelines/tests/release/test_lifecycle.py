"""Approval-first tests use real local Git stores and mocked Azure/OpenShift APIs."""
import copy
from pathlib import Path
import unittest
from unittest.mock import patch
import yaml
import test_candidate as candidate_tests
import release_lifecycle as life
import release_prepare as rp

PLAN = 'eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee'
EXEC = 'ffffffff-ffff-ffff-ffff-ffffffffffff'


class LifecycleTest(unittest.TestCase):
    def setUp(self):
        self.fixture = candidate_tests.CandidateTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.f = self.fixture.f
        self.config = self.fixture.config
        self.config['foundationVersioning']['revision'] = 'master'
        self.prepared = rp.prepare(self.config, '2.0.0', PLAN, self.f.API, planner=life.plan)
        self.source_commit = self.prepared['manifest-commit']
        self.f.git(self.f.release, 'merge', '--no-ff', 'release/proposals/'+PLAN, '-m', 'approved merge fixture')
        self.merge_commit = self.f.git(self.f.release, 'rev-parse', 'HEAD')
        self.pr = {'pullRequestId': 42, 'repository': {'remoteUrl': self.config['repository'], 'project': {'id': PLAN}},
                   'sourceRefName': 'refs/heads/release/proposals/'+PLAN, 'targetRefName': 'refs/heads/ocp',
                   'status': 'completed', 'mergeStatus': 'succeeded', 'createdBy': {'id': 'author'},
                   'lastMergeSourceCommit': {'commitId': self.source_commit}, 'lastMergeCommit': {'commitId': self.merge_commit},
                   'reviewers': [{'id': 'reviewer', 'vote': 10}]}
        self.policies = [{'configuration': {'isBlocking': True, 'isEnabled': True,
                          'settings': {'minimumApproverCount': 1, 'resetOnSourcePush': True, 'creatorVoteCounts': False}}, 'status': 'approved'}]
        self.refs = {}
        self.calls = []
        owner = self
        class API:
            def __init__(self, transport, version='6.0'):
                self.is_release = transport.url == str(owner.f.release)
                self.base = 'https://azure.invalid/Org/Project/_apis/git/repositories/release'
                self.api_version = version
            def call(self, method, path, body=None, query=None):
                owner.calls.append((method, path))
                if path == '/pullrequests':
                    assert query['searchCriteria.sourceRefName'] == 'refs/heads/release/proposals/'+PLAN
                    assert query['searchCriteria.targetRefName'] == 'refs/heads/ocp'
                    return {'value': [copy.deepcopy(owner.pr)]}
                if path.startswith('/pullrequests/'):
                    return copy.deepcopy(owner.pr)
                if path == '/evaluations':
                    return {'value': copy.deepcopy(owner.policies)}
                if path == '/refs' and method == 'GET':
                    return {'value': [{'name': name, 'objectId': sha} for name, sha in owner.refs.items()]}
                if path == '/refs' and method == 'POST':
                    ref = body[0]
                    owner.refs[ref['name']] = ref['newObjectId']
                    return {'value': [{'success': True}]}
                raise AssertionError((method, path))
        self.API = API

    def manifest(self):
        store = self.f.local_catalog({**self.config['foundationVersioning'], 'directory':'releases'}, self.f.original_release_class)
        return store.request(PLAN)['manifest']

    def test_plan_captures_sources_without_builds_or_images(self):
        manifest = self.manifest()
        self.assertEqual(manifest['release']['workflow'], 'approval-first')
        apps = [c for c in manifest['changes'] if c['type'] == 'application']
        self.assertEqual(len(apps), 2)
        self.assertTrue(all(c['source']['commit'] == self.f.source_commit and 'imageDigest' not in c for c in apps))
        self.assertEqual(manifest['evidence']['versioningRevision'], 'master')

    def test_plan_captures_new_3scale_source_without_prior_publication(self):
        (self.f.source/'new-change.txt').write_text('new release source')
        self.f.git(self.f.source,'add','.')
        self.f.git(self.f.source,'commit','-qm','source ahead of publication')
        latest = self.f.git(self.f.source,'rev-parse','HEAD')
        before = self.f.git(self.f.gitops,'rev-parse','HEAD')
        with patch.object(rp,'Catalog',side_effect=AssertionError('Prepare must not require old Foundation records')):
            manifest = life.plan(self.config,self.fixture.inputs,self.f.target,'inputs-hash',[])
        chart = next(c for c in manifest['changes'] if c['type']=='application-foundation')
        self.assertEqual(chart['source']['commit'],latest)
        self.assertTrue(chart['buildAfterApproval'])
        self.assertEqual(chart['chartVersion'],'1.2.3')
        self.assertNotIn('chartDigest',chart)
        self.assertEqual(self.f.git(self.f.gitops,'rev-parse','HEAD'),before)
        self.assertEqual(life.foundation_preflight(self.config,manifest),[chart])

    def test_environment_is_approved_and_unmapped_targets_fail_before_writes(self):
        self.assertEqual(self.manifest()['release']['environment'], 'preprod')
        self.assertEqual(life.target_environment(self.config, 'preprod'), 'preprod')
        for environment in ('dr', 'unknown', ''):
            with self.subTest(environment=environment), self.assertRaises(ValueError):
                life.target_environment(self.config, environment)
        inputs = copy.deepcopy(self.fixture.inputs)
        inputs['release']['environment'] = 'prod'
        with patch.object(rp, 'collect') as collect:
            with self.assertRaisesRegex(ValueError, 'input environment differs'):
                life.plan(self.config, inputs, self.f.target, rp.fingerprint(inputs), [])
            collect.assert_not_called()
        cluster = candidate_tests.Cluster(self.fixture.saved, self.fixture.foundation)
        with self.assertRaises(ValueError):
            life.approved({**self.config, 'environment':'prod'},42,self.API)
        self.assertEqual(cluster.calls, [])
        self.assertEqual(self.refs, {})

    def test_valid_merged_approval_binds_exact_manifest(self):
        manifest, selected, evidence, _ = life.approved(self.config, 42, self.API)
        self.assertEqual(evidence['manifestCommit'], self.merge_commit)
        self.assertEqual(evidence['manifestHash'], rp.fingerprint(manifest))
        self.assertEqual(selected['backend'], ['acl-service'])

    def test_version_lookup_validates_merged_plan_and_passes_expected_identity(self):
        with patch.object(life, 'execute', return_value={'status': 'test'}) as execute:
            result = life.execute_version(self.config, '2.0.0-rc.1', EXEC, 'runner', object(), self.API)
        self.assertEqual(result, {'status': 'test'})
        self.assertEqual(execute.call_args.args[1], '42')
        self.assertEqual(execute.call_args.kwargs['expected_version'], '2.0.0-rc.1')
        self.assertEqual(execute.call_args.kwargs['expected_hash'], rp.fingerprint(self.manifest()))

    def test_version_lookup_rejects_invalid_or_missing_version_before_execution(self):
        for version in ['../x', '1.0.0', '01.0.0-rc.1', '2.0.0-rc.99']:
            with self.subTest(version=version), patch.object(life, 'execute') as execute:
                with self.assertRaises(ValueError):
                    life.execute_version(self.config, version, EXEC, 'runner', object(), self.API)
                execute.assert_not_called()

    def test_version_execution_rejects_post_merge_manifest_edits_before_any_writes(self):
        path = self.f.release / self.prepared['manifest-path']
        manifest = yaml.safe_load(path.read_text())
        manifest['release']['databaseDependency'] = True
        path.write_text(yaml.safe_dump(manifest))
        self.f.git(self.f.release, 'add', '.')
        self.f.git(self.f.release, 'commit', '-qm', 'unapproved edit')
        cluster = candidate_tests.Cluster(self.fixture.saved, self.fixture.foundation)
        with self.assertRaisesRegex(ValueError, 'differs from its approved'):
            life.execute_version(self.config, '2.0.0-rc.1', EXEC, 'runner', cluster, self.API)
        self.assertEqual(cluster.calls, [])
        self.assertEqual(self.refs, {})

    def test_version_lookup_rejects_missing_or_ambiguous_approval(self):
        original = self.API
        for rows in ([], [self.pr, self.pr]):
            class LookupAPI(original):
                def call(inner, method, path, body=None, query=None):
                    if path == '/pullrequests':
                        return {'value': rows}
                    return super().call(method, path, body, query)
            cluster = candidate_tests.Cluster(self.fixture.saved, self.fixture.foundation)
            with self.assertRaisesRegex(ValueError, 'Exactly one completed'):
                life.execute_version(self.config, '2.0.0-rc.1', EXEC, 'runner', cluster, LookupAPI)
            self.assertEqual(cluster.calls, [])
            self.assertEqual(self.refs, {})

    def test_version_execution_rejects_unapproved_pr_before_any_builds(self):
        self.pr['status'] = 'active'
        cluster = candidate_tests.Cluster(self.fixture.saved, self.fixture.foundation)
        with self.assertRaises(ValueError):
            life.execute_version(self.config, '2.0.0-rc.1', EXEC, 'runner', cluster, self.API)
        self.assertEqual(cluster.calls, [])
        self.assertEqual(self.refs, {})

    def test_webhook_merge_mismatch_stops_before_execution_writes(self):
        cluster = candidate_tests.Cluster(self.fixture.saved, self.fixture.foundation)
        with self.assertRaisesRegex(ValueError, 'Webhook merge commit differs'):
            life.execute(self.config, 42, EXEC, 'webhook', cluster, self.API, expected_merge='0'*40)
        self.assertEqual(cluster.calls, [])
        self.assertEqual(self.refs, {})

    def test_active_pr_self_approval_bypass_and_policy_failure_are_blocked(self):
        variants = [dict(self.pr,status='active'), dict(self.pr, completionOptions={'bypassPolicy': True}),
                    dict(self.pr, reviewers=[{'id':'author','vote':10}]),
                    dict(self.pr, reviewers=[{'id':'group','vote':10,'isContainer':True}]), dict(self.pr,targetRefName='refs/heads/master')]
        for pr in variants:
            with self.subTest(pr=pr), self.assertRaises(ValueError):
                life.validate_approval(pr, self.config, 42, self.policies)
        with self.assertRaises(ValueError):
            life.validate_approval(self.pr, self.config, 42, [])
        bad = copy.deepcopy(self.policies)
        bad[0]['configuration']['settings']['resetOnSourcePush'] = False
        with self.assertRaises(ValueError):
            life.validate_approval(self.pr, self.config, 42, bad)

    def test_reviewer_policy_flag_mismatch_reports_only_safe_values(self):
        for key, value in [('creatorVoteCounts', True), ('resetOnSourcePush', False),
                           ('minimumApproverCount', 0), ('minimumApproverCount', '1')]:
            policy = copy.deepcopy(self.policies)
            policy[0]['configuration']['id'] = 321
            policy[0]['configuration']['settings'][key] = value
            policy[0]['configuration']['settings']['unrelatedSensitiveField'] = 'do-not-log'
            with self.subTest(key=key, value=value), self.assertRaisesRegex(ValueError, 'Azure returned: policy 321') as error:
                life.validate_approval(self.pr, self.config, 42, policy)
            self.assertNotIn('do-not-log', str(error.exception))
        policy = copy.deepcopy(self.policies)
        del policy[0]['configuration']['settings']['creatorVoteCounts']
        with self.assertRaisesRegex(ValueError, 'creatorVoteCounts=unset'):
            life.validate_approval(self.pr, self.config, 42, policy)

    def test_not_applicable_policy_does_not_block_an_approved_required_reviewer(self):
        unrelated = {'configuration': {'id': 9, 'isBlocking': True, 'isEnabled': True}, 'status': 'notApplicable'}
        self.assertEqual(life.validate_approval(self.pr, self.config, 42, self.policies+[unrelated]), PLAN)
        with self.assertRaisesRegex(ValueError, 'No applicable enabled Required'):
            life.validate_approval(self.pr, self.config, 42, [unrelated])

    def test_policy_errors_identify_missing_or_unapproved_evidence(self):
        with self.assertRaisesRegex(ValueError, 'evaluations returned: 0'):
            life.validate_approval(self.pr, self.config, 42, [])
        for status in ('queued', 'running', 'rejected', 'broken'):
            policy = copy.deepcopy(self.policies)
            policy[0]['configuration']['id'] = 123
            policy[0]['status'] = status
            with self.assertRaisesRegex(ValueError, 'policy 123: '+status):
                life.validate_approval(self.pr, self.config, 42, policy)
        policy = copy.deepcopy(self.policies)
        policy[0]['configuration']['isBlocking'] = False
        with self.assertRaisesRegex(ValueError, 'No applicable enabled Required'):
            life.validate_approval(self.pr, self.config, 42, policy)

    def test_manifest_changed_in_merge_is_rejected(self):
        path = self.f.release / self.prepared['manifest-path']
        path.write_text(path.read_text().replace('databaseDependency: false','databaseDependency: true'))
        self.f.git(self.f.release, 'add', '.')
        self.f.git(self.f.release, 'commit', '-qm', 'tampered merge fixture')
        self.pr['lastMergeCommit']['commitId'] = self.f.git(self.f.release, 'rev-parse','HEAD')
        with self.assertRaisesRegex(ValueError, 'Merged manifest differs'):
            life.approved(self.config, 42, self.API)

    def test_changed_deployment_mapping_is_rejected(self):
        self.config['applications']['frontend']['gitops']['branch'] = 'production'
        with self.assertRaisesRegex(ValueError, 'mapping differs'):
            life.approved(self.config, 42, self.API)

    def test_source_release_branch_reuse_and_conflict(self):
        source = self.manifest()['changes'][-1]['source']
        branch = life.release_branch(self.config['applications']['frontend'], source, '2.0.0-rc.1', self.API)
        self.assertEqual(branch['branch'], 'release/2.0.0-rc.1')
        self.assertEqual(life.release_branch(self.config['applications']['frontend'], source, '2.0.0-rc.1', self.API), branch)
        self.refs['refs/heads/release/2.0.0-rc.1'] = '0'*40
        with self.assertRaises(ValueError):
            life.release_branch(self.config['applications']['frontend'], source, '2.0.0-rc.1', self.API)

    def test_execute_after_approval_records_actual_artifacts_and_reuses_success(self):
        self.fixture.record_applications()
        repo = self.f.remotes[self.f.urls['versioning']]
        for scope, uid in [('backend',candidate_tests.BACK), ('frontend',candidate_tests.FRONT)]:
            path = repo / ('environments/preprod/runs/preprod/'+scope+'-'+uid+'.yaml')
            record = yaml.safe_load(path.read_text())
            record['sourceRevision'] = 'release/2.0.0-rc.1'
            path.write_text(yaml.safe_dump(record))
        self.f.git(repo,'add','.')
        self.f.git(repo,'commit','-qm','release branch build records')
        cluster = candidate_tests.Cluster(self.fixture.saved, self.fixture.foundation)
        with patch.object(life, 'foundation_preflight', side_effect=lambda config,m: [c for c in m['changes'] if c['type']=='application-foundation']):
            record = life.execute_version(self.config,'2.0.0-rc.1',EXEC,'executor',cluster,self.API)
            self.assertEqual(record['status'],'gitops-updated')
            self.assertEqual(record['deploymentHealth'],'not-checked-argo-disabled')
            self.assertEqual(len(record['changes']),3)
            foundation = next(c for c in record['changes'] if c['type']=='application-foundation')
            self.assertIn('build', foundation)
            self.assertTrue(foundation['build']['runName'].startswith('release-foundation-'))
            child = next(r for r in cluster.objects.values() if r.get('spec',{}).get('pipelineRef',{}).get('name')=='application-3scale-ci')
            params = {p['name']:p['value'] for p in child['spec']['params']}
            approved = next(c for c in self.manifest()['changes'] if c['type']=='application-foundation')
            self.assertEqual(params['source-commit'], approved['source']['commit'])
            self.assertEqual(params['source-revision'], approved['source']['branch'])
            import json
            self.assertEqual(json.loads(params['approved-foundation']), approved)
            self.assertTrue(any(c.get('imageDigest') for c in record['changes']))
            self.assertEqual(life.execute(self.config,42,EXEC,'executor',cluster,self.API,expected_merge=self.merge_commit),record)
        self.assertEqual(self.calls[0][1],'/pullrequests')
        self.assertEqual(self.calls[1][1],'/pullrequests/42')
        self.assertEqual(self.calls[2][1],'/evaluations')
        self.assertTrue(self.refs)

    def test_approved_source_build_records_new_configuration_commit_and_digest(self):
        import subprocess
        import foundation_versioning as fv
        self.fixture.record_applications()
        repo = self.f.remotes[self.f.urls['versioning']]
        for scope, uid in [('backend',candidate_tests.BACK),('frontend',candidate_tests.FRONT)]:
            path = repo / ('environments/preprod/runs/preprod/'+scope+'-'+uid+'.yaml')
            record = yaml.safe_load(path.read_text())
            record['sourceRevision'] = 'release/2.0.0-rc.1'
            path.write_text(yaml.safe_dump(record))
        self.f.git(repo,'add','.')
        self.f.git(repo,'commit','-qm','release build records')
        cluster = candidate_tests.Cluster(self.fixture.saved,self.fixture.foundation)
        create = cluster.create
        baseline = self.f.git(self.f.gitops,'rev-parse','HEAD')
        def build(resource):
            if resource.get('spec',{}).get('pipelineRef',{}).get('name') == 'application-3scale-ci':
                (self.f.gitops/'envs/preprod/values.yaml').write_text('newGeneratedConfiguration: true\n')
                self.f.git(self.f.gitops,'add','.')
                self.f.git(self.f.gitops,'commit','-qm','approved source-generated configuration')
                commit = self.f.git(self.f.gitops,'rev-parse','HEAD')
                snapshot = copy.deepcopy(self.f.snapshot)
                snapshot['files'] = fv.files(self.f.gitops/'envs/preprod')
                self.f.local_catalog(self.config['foundationVersioning']).write({fv.configuration_key(self.f.c,commit):snapshot})
                self.fixture.foundation['gitops-commit'] = commit
            return create(resource)
        cluster.create = build
        real = subprocess.run
        def command(args, **kwargs):
            if args[:2] == ['helm','pull']:
                return subprocess.CompletedProcess(args,0,'Digest: '+self.f.artifact['digest'],'')
            return real(args, **kwargs)
        with patch.object(subprocess,'run',side_effect=command):
            record = life.execute_version(self.config,'2.0.0-rc.1',EXEC,'executor',cluster,self.API)
        chart = next(c for c in record['changes'] if c['type']=='application-foundation')
        self.assertNotEqual(chart['configuration']['commit'],baseline)
        self.assertEqual(chart['configuration']['commit'],self.f.git(self.f.gitops,'rev-parse','HEAD'))
        self.assertEqual(chart['chartDigest'],self.f.artifact['digest'])
        self.assertNotIn('buildAfterApproval',chart)

    def test_unapproved_foundation_outputs_cannot_complete_release(self):
        self.fixture.record_applications()
        wrong = {**self.fixture.foundation, 'chart-digest': 'sha256:'+'b'*64}
        cluster = candidate_tests.Cluster(self.fixture.saved, wrong)
        with patch.object(life, 'foundation_preflight', side_effect=lambda config,m: [c for c in m['changes'] if c['type']=='application-foundation']):
            with self.assertRaisesRegex(ValueError, 'Foundation evidence differs'):
                life.execute_version(self.config,'2.0.0-rc.1',EXEC,'executor',cluster,self.API)
        store = self.f.local_catalog({**self.config['foundationVersioning'],'directory':'releases'}, self.f.original_release_class)
        self.assertIsNone(store.read('executions/2.0.0-rc.1/preprod.yaml'))

    def test_foundation_reuses_approved_chart_and_rejects_digest_or_gitops_changes(self):
        import subprocess
        manifest = rp.collect(self.config, {'release':self.fixture.inputs['release'],
            'changes':[{'type':'application-foundation','component':'3scale'}]}, self.f.target, 'hash')
        chart = next(c for c in manifest['changes'] if c['type'] == 'application-foundation')
        real = subprocess.run
        digest = [chart['chartDigest']]
        def command(args, **kwargs):
            if args[0] == 'helm':
                self.assertEqual(args[1], 'pull')
                return subprocess.CompletedProcess(args, 0, 'Digest: ' + digest[0], '')
            return real(args, **kwargs)
        with patch.object(subprocess, 'run', side_effect=command):
            self.assertEqual(life.foundation_preflight(self.config, manifest), [chart])
            digest[0] = 'sha256:'+'0'*64
            with self.assertRaisesRegex(ValueError, 'digest changed'):
                life.foundation_preflight(self.config, manifest)
            (self.f.gitops / 'envs/preprod/values.yaml').write_text('moved: true\n')
            self.f.git(self.f.gitops, 'add', '.')
            self.f.git(self.f.gitops, 'commit', '-qm', 'configuration moved')
            with self.assertRaisesRegex(ValueError, 'changed after approval'):
                life.foundation_preflight(self.config, manifest)

    def test_unapproved_execution_has_no_child_or_source_branch_writes(self):
        self.pr['status'] = 'active'
        cluster = candidate_tests.Cluster(self.fixture.saved,self.fixture.foundation)
        with self.assertRaises(ValueError):
            life.execute(self.config,42,EXEC,'executor',cluster,self.API)
        self.assertEqual(cluster.calls,[])
        self.assertEqual(self.refs,{})

    def test_product_counter_continues_above_existing_product_snapshot(self):
        repo = self.f.remotes[self.f.urls['versioning']]
        path = repo / 'environments/preprod/product/preprod.yaml'
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text('version: 2.0.0-rc.7\n')
        self.f.git(repo,'add','.')
        self.f.git(repo,'commit','-qm','existing product high water mark')
        store = self.f.local_catalog({**self.config['foundationVersioning'],'directory':'releases'}, self.f.original_release_class)
        record = store.reserve('new-request','2.0.0',{'release':{'initialBaseline':True}})
        self.assertEqual(record['manifest']['release']['id'],'2.0.0-rc.8')




class HotfixTest(unittest.TestCase):
    def setUp(self):
        self.owner = LifecycleTest()
        self.owner.setUp()
        self.addCleanup(self.owner.doCleanups)
        self.f, self.config = self.owner.f, self.owner.config
        self.plan_id = 'abababab-abab-abab-abab-abababababab'
        self.production = '1.0.0-2026-12-15'
        self.branches = {'backend':'hotfix/backend-1.0.1','frontend':'hotfix/frontend-1.0.1'}
        self.config['promotion'] = {'enabled':True,'applications':{}}
        changes = []
        for scope, service in [('backend','acl-service'),('frontend','admin-portal')]:
            target = {'repository':self.f.urls['gitops'],'branch':'production','file':'production/'+scope+'.yaml',
                      'sourceRevision':'ocp-preprod','sourceFile':scope+'.yaml','applicationPrefix':'prod-'}
            self.config['promotion']['applications'][scope] = target
            changes.append({'type':'application','scope':scope,'component':service,
                'source':{'repository':self.f.urls['source'],'branch':'release/1.0.0-rc.1','commit':self.f.source_commit},
                'imageRepository':'registry.invalid/devops/'+service,'imageTag':'1.0.0-rc.1',
                'imageDigest':'sha256:'+'e'*64,'promotionTarget':target})
        self.config['promotion']['foundation'] = {'reuseEnvironment':'preprod','repository':self.f.urls['gitops'],
                                                   'branch':'ocp-preprod','directory':'envs/preprod'}
        self.baseline = {'environment':'prod','status':'gitops-updated','sourceRelease':'1.0.0-rc.1',
            'completedAt':'2026-12-15T12:00:00+00:00','approval':{'releaseId':self.production,'manifestHash':'a'*64},'changes':changes}
        self.store = self.f.local_catalog({**self.config['foundationVersioning'],'directory':'releases'},self.f.original_release_class)
        self.store.write({'executions/'+self.production+'/prod.yaml':self.baseline})
        self.f.git(self.f.gitops,'checkout','-b','production')
        for row in changes:
            path = self.f.gitops/row['promotionTarget']['file']
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text(yaml.safe_dump({'argocd-applications':{'applications':{'prod-'+row['component']:{
                'overrideValues':{'image':{'repository':row['imageRepository'],'tag':row['imageTag']}}}}}}))
        self.f.git(self.f.gitops,'add','.')
        self.f.git(self.f.gitops,'commit','-qm','production baseline references')
        self.f.git(self.f.gitops,'checkout','ocp-preprod')
        for scope, branch in self.branches.items():
            if scope == 'frontend':
                self.f.git(self.f.source,'branch',branch,self.branches['backend'])
                continue
            self.f.git(self.f.source,'checkout','-b',branch,self.f.source_commit)
            (self.f.source/'hotfix.txt').write_text(branch)
            self.f.git(self.f.source,'add','.')
            self.f.git(self.f.source,'commit','-qm','hotfix source change')
            self.f.git(self.f.source,'checkout','dev')
        owner = self.owner
        self.archived_prs = {}
        fixture = self
        class API(owner.API):
            def proposal(self,*args):
                return 43
            def call(self,method,path,body=None,query=None):
                prs = {**fixture.archived_prs,owner.pr['pullRequestId']:owner.pr}
                if path == '/pullrequests':
                    return {'value':[copy.deepcopy(pr) for pr in prs.values()
                        if pr['sourceRefName'] == query['searchCriteria.sourceRefName']]}
                if path.startswith('/pullrequests/'):
                    return copy.deepcopy(prs[int(path.rsplit('/',1)[1])])
                return super().call(method,path,body,query)
        self.API = API

    def prepare(self, base='', branches=None):
        return life.prepare_hotfix(self.config,base,self.plan_id,self.production,
                                   self.branches if branches is None else branches,self.f.API)

    def approve(self):
        result = self.prepare()
        self.f.git(self.f.release,'merge','--no-ff','release/proposals/'+self.plan_id,'-m','approved hotfix')
        self.owner.pr.update(sourceRefName='refs/heads/release/proposals/'+self.plan_id,
            lastMergeSourceCommit={'commitId':result['manifest-commit']},
            lastMergeCommit={'commitId':self.f.git(self.f.release,'rev-parse','HEAD')})
        return result

    def test_prepare_calculates_patch_pins_each_hotfix_source_and_preserves_normal_sources(self):
        result = self.prepare()
        self.assertEqual(result['release-version'],'1.0.1-rc.1')
        manifest = self.store.request(self.plan_id)['manifest']
        self.assertEqual(manifest['release']['type'],'hotfix')
        self.assertEqual(manifest['release']['productionBaseline']['executionHash'],rp.fingerprint(self.baseline))
        for scope, branch in self.branches.items():
            row = next(c for c in manifest['changes'] if c.get('scope') == scope)
            self.assertEqual(row['source']['branch'],branch)
            self.assertEqual(row['source']['commit'],self.f.git(self.f.source,'rev-parse',branch))
            self.assertEqual(self.config['applications'][scope]['sourceRevision'],'dev')
        foundation = next(c for c in manifest['changes'] if c['type']=='application-foundation')
        self.assertNotIn('buildAfterApproval',foundation)
        self.assertEqual(foundation['chartDigest'],self.f.artifact['digest'])
        self.assertEqual(self.prepare(),result)

    def test_patch_override_and_missing_production_baseline_are_rejected(self):
        with self.assertRaisesRegex(ValueError,'next PROD patch 1.0.1'):
            self.prepare('9.9.9')
        with self.assertRaisesRegex(ValueError,'completed approved PROD'):
            life.prepare_hotfix(self.config,'',self.plan_id,'9.0.0-2026-12-15',self.branches,self.f.API)
        self.assertIsNone(self.store.request(self.plan_id))

    def test_invalid_missing_unrelated_and_empty_hotfix_branches_are_rejected(self):
        self.f.git(self.f.source,'branch','hotfix/empty',self.f.source_commit)
        root = self.f.git(self.f.source,'rev-list','--max-parents=0','HEAD')
        self.f.git(self.f.source,'checkout','-b','hotfix/unrelated',root)
        (self.f.source/'unrelated.txt').write_text('unrelated history')
        self.f.git(self.f.source,'add','.')
        self.f.git(self.f.source,'commit','-qm','not based on production')
        self.f.git(self.f.source,'checkout','dev')
        for branches in ({'backend':self.branches['backend']},
                         {**self.branches,'backend':'dev'},
                         {**self.branches,'backend':'hotfix/../../bad'},
                         {**self.branches,'backend':'hotfix/empty'},
                         {**self.branches,'backend':'hotfix/unrelated'}):
            with self.subTest(branches=branches),self.assertRaises(ValueError):
                self.prepare(branches=branches)
        self.assertIsNone(self.store.request(self.plan_id))

    def test_independent_repository_sources_and_shallow_hotfix_history(self):
        frontend = self.f.root/'frontend-hotfix-source'
        self.f.git(self.f.root,'clone','--no-hardlinks',str(self.f.source),str(frontend))
        self.f.git(frontend,'config','user.name','Test')
        self.f.git(frontend,'config','user.email','test@example.invalid')
        self.f.git(frontend,'checkout','-b',self.branches['frontend'],self.f.source_commit)
        (frontend/'frontend-fix.txt').write_text('independent frontend fix')
        self.f.git(frontend,'add','.')
        self.f.git(frontend,'commit','-qm','frontend hotfix')
        url = 'https://azure.invalid/Org/Project/_git/frontend-hotfix'
        self.f.remotes[url] = frontend
        self.config['applications']['frontend']['sourceRepository'] = url
        commands = []
        def transport(repository,revision):
            store = self.f.local_catalog({'repository':repository,'revision':revision})
            if repository == url:
                store.url = frontend.as_uri()
                original = store.git
                def git(directory,*args,**kwargs):
                    commands.append(args)
                    return original(directory,*args,**kwargs)
                store.git = git
            return store
        selected = candidate_tests.rc.validate_selection(self.config,self.owner.fixture.inputs)
        with patch.object(rp,'transport',side_effect=transport):
            sources = life.hotfix_sources(self.config,self.baseline,selected,self.branches)
        self.assertEqual(sources['frontend']['repository'],url)
        self.assertNotEqual(sources['frontend']['commit'],sources['backend']['commit'])
        self.assertTrue(any('--unshallow' in command for command in commands))

    def test_changed_prod_references_or_newer_baseline_block_prepare(self):
        self.f.git(self.f.gitops,'checkout','production')
        path = self.f.gitops/'production/backend.yaml'
        path.write_text(path.read_text().replace('1.0.0-rc.1','1.0.0-rc.2'))
        self.f.git(self.f.gitops,'add','.')
        self.f.git(self.f.gitops,'commit','-qm','another production artifact')
        with self.assertRaisesRegex(ValueError,'Current PROD image differs'):
            self.prepare()
        newer = copy.deepcopy(self.baseline)
        newer['completedAt'] = '2026-12-16T12:00:00+00:00'
        newer['approval']['releaseId'] = '1.0.1-2026-12-16'
        self.store.write({'executions/1.0.1-2026-12-16/prod.yaml':newer})
        with self.assertRaisesRegex(ValueError,'latest completed PROD'):
            self.prepare()

    def hotfix_execution(self):
        self.fixture = self.owner.fixture
        self.fixture.record_applications()
        repo = self.f.remotes[self.f.urls['versioning']]
        saved = copy.deepcopy(self.fixture.saved)
        for scope, uid in [('backend',candidate_tests.BACK),('frontend',candidate_tests.FRONT)]:
            commit = self.f.git(self.f.source,'rev-parse',self.branches[scope])
            saved['sources'][scope]['commit'] = commit
            path = repo/('environments/preprod/runs/preprod/'+scope+'-'+uid+'.yaml')
            record = yaml.safe_load(path.read_text())
            record.update(sourceRevision='release/1.0.1-rc.1',sourceCommit=commit)
            path.write_text(yaml.safe_dump(record))
        self.f.git(repo,'add','.')
        self.f.git(repo,'commit','-qm','hotfix build evidence')
        return candidate_tests.Cluster(saved,self.fixture.foundation)

    def test_approval_builds_exact_hotfix_commits_even_if_branches_advance(self):
        self.approve()
        cluster = self.hotfix_execution()
        pinned = {s:self.f.git(self.f.source,'rev-parse',b) for s,b in self.branches.items()}
        branch = self.branches['backend']
        self.f.git(self.f.source,'checkout',branch)
        (self.f.source/'later.txt').write_text('not approved')
        self.f.git(self.f.source,'add','.')
        self.f.git(self.f.source,'commit','-qm','later unapproved branch advance')
        self.f.git(self.f.source,'checkout','dev')
        with patch.object(life,'foundation_preflight',side_effect=lambda c,m:[x for x in m['changes'] if x['type']=='application-foundation']):
            record = life.execute_version(self.config,'1.0.1-rc.1',EXEC,'hotfix-executor',cluster,self.API)
        self.assertEqual(record['releaseType'],'hotfix')
        for scope, commit in pinned.items():
            self.assertEqual(self.owner.refs['refs/heads/release/1.0.1-rc.1'],pinned['frontend'])
            row = next(c for c in record['changes'] if c.get('scope')==scope)
            self.assertEqual(row['source']['commit'],commit)
            self.assertEqual(row['source']['branch'],'release/1.0.1-rc.1')
        self.assertEqual(record['productionBaseline']['releaseVersion'],self.production)
        import release_promotion as promotion
        import test_promotion as promotion_tests
        self.archived_prs[42] = copy.deepcopy(self.owner.pr)
        prod_plan = 'cdcdcdcd-cdcd-cdcd-cdcd-cdcdcdcdcdcd'
        result = promotion.prepare({**self.config,'environment':'prod','releaseType':'hotfix'},'1.0.1-rc.1',prod_plan,self.API)
        self.f.git(self.f.release,'merge','--no-ff','release/proposals/'+prod_plan,'-m','approved hotfix production')
        self.owner.pr.update(pullRequestId=43,sourceRefName='refs/heads/release/proposals/'+prod_plan,
            lastMergeSourceCommit={'commitId':result['manifest-commit']},
            lastMergeCommit={'commitId':self.f.git(self.f.release,'rev-parse','HEAD')})
        prod_cluster = promotion_tests.Cluster(foundation=lambda run:promotion.run_foundation(
            self.config,'1.0.1-rc.1',run['metadata']['uid'],run['metadata']['name'],result['release-version'],
            'dddddddd-dddd-dddd-dddd-dddddddddddd',self.API))
        with patch.object(life,'foundation_preflight',side_effect=lambda c,m:[x for x in m['changes'] if x['type']=='application-foundation']):
            promoted = life.execute_version(self.config,result['release-version'],
                'dddddddd-dddd-dddd-dddd-dddddddddddd','hotfix-prod',prod_cluster,self.API)
        self.assertEqual(promoted['releaseType'],'hotfix')
        self.assertEqual(promoted['sourceRelease'],'1.0.1-rc.1')
        self.assertEqual({c['component']:c.get('imageDigest',c.get('chartDigest')) for c in promoted['changes']},
                         {c['component']:c.get('imageDigest',c.get('chartDigest')) for c in record['changes']})
        self.assertTrue(all('build' not in x['spec']['pipelineRef']['name'] for x in prod_cluster.objects.values()))

    def test_unapproved_or_changed_production_baseline_starts_no_children(self):
        self.approve()
        cluster = self.hotfix_execution()
        self.owner.pr['status'] = 'active'
        with self.assertRaises(ValueError):
            life.execute(self.config,42,EXEC,'blocked-hotfix',cluster,self.API)
        self.owner.pr['status'] = 'completed'
        self.f.git(self.f.gitops,'checkout','production')
        path = self.f.gitops/'production/backend.yaml'
        path.write_text(path.read_text().replace('1.0.0-rc.1','1.0.0-rc.2'))
        self.f.git(self.f.gitops,'add','.')
        self.f.git(self.f.gitops,'commit','-qm','production moved after approval')
        with self.assertRaisesRegex(ValueError,'Current PROD image differs'):
            life.execute(self.config,42,EXEC,'blocked-hotfix',cluster,self.API)
        self.assertEqual(cluster.calls,[])
        self.assertEqual(self.owner.refs,{})


if __name__ == '__main__':
    unittest.main()
