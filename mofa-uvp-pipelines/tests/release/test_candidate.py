"""Combined coordinator tests: local Git evidence plus mocked OpenShift runs."""
import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import yaml
import test_prepare as original_tests
ROOT = original_tests.ROOT
import release_prepare as rp
import release_candidate as rc

UID = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa'
BACK = 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb'
FRONT = 'cccccccc-cccc-cccc-cccc-cccccccccccc'
FOUND = 'dddddddd-dddd-dddd-dddd-dddddddddddd'


class Cluster:
    namespace = 'devops'
    def __init__(self, saved, foundation, delayed=False):
        self.objects = {}
        self.calls = []
        self.saved = saved
        self.foundation = foundation
        self.delayed = delayed
        self.failed = False
        self.wrong_owner = False
        self.wrong_task_uid = False
        self.missing_task = False
    def get(self, kind, name):
        self.calls.append(('get', kind, name))
        if kind == 'taskrun' and name in ('backend-dispatch', 'frontend-dispatch'):
            if self.missing_task:
                return None
            scope = name.split('-')[0]
            launcher = next(obj for obj in self.objects.values() if obj.get('kind') == 'PipelineRun' and
                            obj['spec']['pipelineRef']['name'] == 'application-'+scope+'-build')
            return {'metadata': {'name': name, 'uid': scope+'-dispatch-task-uid',
                    'labels': {'tekton.dev/pipelineTask': 'dispatch'},
                    'ownerReferences': [{'kind':'PipelineRun','name':launcher['metadata']['name'],
                                         'uid':'another-launcher' if self.wrong_owner else launcher['metadata']['uid']}]},
                    'status': {'conditions':[{'type':'Succeeded','status':'True'}],
                               'results':[{'name':'pipeline-run','value':scope+'-actual'},
                                          {'name':'commit','value':self.saved['sources'][scope]['commit']}]}}
        if name in ('backend-actual', 'frontend-actual'):
            scope = name.split('-')[0]
            return {'metadata': {'name': name, 'uid': BACK if scope == 'backend' else FRONT,
                    'labels': {'customer.mofa.gov.sa/dispatch-uid': 'wrong-task' if self.wrong_task_uid else scope+'-dispatch-task-uid'},
                    'annotations': {'customer.mofa.gov.sa/source-commit': self.saved['sources'][scope]['commit'],
                                    'customer.mofa.gov.sa/dispatcher': scope+'-dispatch'}},
                    'status': {'conditions': [{'type': 'Succeeded', 'status': 'False' if self.failed else 'Unknown' if self.delayed else 'True'}]}}
        return self.objects.get(name)
    def create(self, resource):
        name = resource['metadata']['name']
        self.calls.append(('create', resource['kind'], name))
        if name in self.objects:
            return self.objects[name]
        result = copy.deepcopy(resource)
        if resource['kind'] == 'PipelineRun':
            scope = next(scope for scope in ('backend', 'frontend', 'foundation') if name.startswith('release-'+scope+'-'))
            result['metadata']['uid'] = FOUND if scope == 'foundation' else scope + '-entry'
            values = {'build-pipeline-run': scope + '-actual'} if scope != 'foundation' else self.foundation
            result['status'] = {'conditions': [{'type': 'Succeeded', 'status': 'True'}],
                                'results': [{'name': k, 'value': v} for k, v in values.items()]}
        self.objects[name] = result
        return result


class CandidateTest(unittest.TestCase):
    def setUp(self):
        self.f = original_tests.PrepareTest()
        self.f.setUp()
        self.addCleanup(self.f.tearDown)
        f = self.f
        self.config = f.config
        self.config.update(environment='preprod', serviceAccount='pipeline', foundationWorkspaceSize='3Gi',
                           applicationVersioning={'enabled': True, 'directory': 'environments/preprod', 'environment': 'preprod'})
        self.config['applications'] = {scope: {'enabled': True, 'sourceRepository': f.urls['source'], 'sourceRevision': 'dev',
            'services': ['acl-service'] if scope == 'backend' else ['admin-portal'], 'env': 'dev', 'imageRepository': 'registry.invalid/devops',
            'gitops': {'repository': f.urls['gitops'], 'branch': 'ocp-preprod', 'file': scope+'.yaml'}} for scope in ('backend', 'frontend')}
        self.inputs = yaml.safe_load((ROOT / 'config/release/seed/release-inputs.yaml').read_text())
        (f.release / 'release-inputs.yaml').write_text(yaml.safe_dump(self.inputs))
        f.git(f.release, 'add', '.')
        f.git(f.release, 'commit', '-qm', 'combined selections')
        f.target = f.git(f.release, 'rev-parse', 'HEAD')
        self.saved = {'inputsCommit': f.target, 'inputsHash': rp.fingerprint(self.inputs),
                      'selected': rc.validate_selection(self.config, self.inputs),
                      'sources': {scope: {'commit': f.source_commit, 'repository': f.urls['source'], 'branch': 'dev'} for scope in ('backend','frontend','foundation')}}
        self.foundation = {'source-commit': f.source_commit, 'chart-version': f.artifact['version'], 'chart-digest': f.artifact['digest'],
                           'gitops-commit': f.git(f.gitops, 'rev-parse', 'HEAD')}
        self.patch = patch.object(rc, 'Catalog', side_effect=f.local_catalog)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def record_applications(self):
        f = self.f
        repo = f.remotes[f.urls['versioning']]
        for scope, uid in (('backend', BACK), ('frontend', FRONT)):
            name = self.saved['selected'][scope][0]
            image_repo = 'registry.invalid/devops/'+name
            digest = 'sha256:'+'e'*64
            record = {'schemaVersion': 1, 'status': 'gitops-updated', 'scope': scope, 'runName': scope+'-actual', 'runId': uid,
                      'environment': 'preprod', 'sourceUrl': f.urls['source'], 'sourceRevision': 'dev', 'sourceCommit': f.source_commit,
                      'buildEnvironment': 'dev', 'selected': [name], 'gitopsCommit': self.foundation['gitops-commit'],
                      'versions': {name: {'version': '1.0.0-rc.5'}},
                      'images': {name: {'repository': image_repo, 'tag': '1.0.0-rc.5', 'digest': digest, 'image': image_repo+'@'+digest}}}
            path = repo / ('environments/preprod/runs/preprod/'+scope+'-'+uid+'.yaml')
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(yaml.safe_dump(record))
        f.git(repo, 'add', '.')
        f.git(repo, 'commit', '-qm', 'completed application evidence')

    def proof(self, cluster=None):
        return rc.build_all(self.config, self.saved, UID, cluster or Cluster(self.saved, self.foundation), sleep=lambda _: None)

    def test_all_three_start_before_waiting_and_real_builds_are_awaited(self):
        cluster = Cluster(self.saved, self.foundation, delayed=True)
        sleeps = []
        def sleep(_):
            sleeps.append(True)
            cluster.delayed = False
        proof = rc.build_all(self.config, self.saved, UID, cluster, sleep=sleep)
        self.assertEqual(len(sleeps), 1)
        self.assertEqual(set(proof['runs']), {'backend','frontend','foundation'})
        self.assertEqual(proof['runs']['backend']['runName'], 'backend-actual')
        creates = [i for i, call in enumerate(cluster.calls) if call[0] == 'create']
        first_poll = next(i for i,c in enumerate(cluster.calls) if c[0] == 'get')
        self.assertTrue(all(i < first_poll for i in creates))

    def test_taskrun_owner_chain_rejects_other_parent_uid_or_missing_dispatcher(self):
        for flag in ('wrong_owner','wrong_task_uid','missing_task'):
            with self.subTest(flag=flag):
                cluster = Cluster(self.saved, self.foundation)
                setattr(cluster, flag, True)
                with self.assertRaises(ValueError):
                    self.proof(cluster)

    def test_recovery_only_reads_existing_component_runs(self):
        cluster = Cluster(self.saved, self.foundation)
        first = self.proof(cluster)
        cluster.calls.clear()
        recovered = rc.build_all(self.config, self.saved, UID, cluster, sleep=lambda _:None, reuse_only=True)
        self.assertEqual(first, recovered)
        self.assertFalse(any(c[0]=='create' for c in cluster.calls))
        empty = Cluster(self.saved, self.foundation)
        with self.assertRaisesRegex(ValueError,'will not start a replacement'):
            rc.build_all(self.config,self.saved,UID,empty,reuse_only=True)

    def test_resume_main_keeps_original_identity_without_recreating_component_runs(self):
        import os
        original_name = 'release-candidate-' + BACK
        cluster = Cluster(self.saved, self.foundation)
        rc.checkpoint(self.config, '2.0.0', UID, original_name, cluster)
        self.proof(cluster)
        cluster.objects[original_name] = {'metadata': {'name': original_name,'uid':UID},
            'spec': {'pipelineRef':{'name':'application-release-candidate-workflow'},
                     'taskRunTemplate':{'serviceAccountName':'pipeline'},
                     'params':[{'name':'base-version','value':'2.0.0'}]},
            'status':{'conditions':[{'type':'Succeeded','status':'False'}]}}
        cluster.calls.clear()
        with patch.dict(os.environ, {'RUN_ID':FRONT,'RUN_NAME':'new-recovery','RUN_NAMESPACE':'devops',
                                     'BASE_VERSION':'','RESUME_RUN':original_name}), \
             patch.object(rc, 'Cluster', return_value=cluster), \
             patch.object(rp, 'read_yaml', return_value=self.config), \
             patch.object(rp, 'prepare', return_value={}) as prepare:
            rc.main()
        self.assertEqual(prepare.call_args.args[:3], (self.config,'2.0.0',UID))
        self.assertFalse(any(call[0]=='create' for call in cluster.calls))

    def test_failed_actual_build_blocks_combined_proof(self):
        cluster = Cluster(self.saved, self.foundation)
        cluster.failed = True
        with self.assertRaisesRegex(ValueError, 'Actual backend build failed'):
            self.proof(cluster)
        self.assertEqual(self.f.pr_calls, [])

    def test_retry_reuses_children_without_duplicate_creations(self):
        cluster = Cluster(self.saved, self.foundation)
        first = self.proof(cluster)
        second = self.proof(cluster)
        self.assertEqual(first, second)
        self.assertEqual(len(cluster.objects), 3)

    def test_checkpoint_pins_sources_and_survives_source_movement(self):
        cluster = Cluster(self.saved, self.foundation)
        first = rc.checkpoint(self.config, '2.0.0', UID, 'parent', cluster)
        with patch.object(rp, 'transport', side_effect=AssertionError('must use saved checkpoint')):
            self.assertEqual(rc.checkpoint(self.config, '2.0.0', UID, 'parent', cluster), first)
        with self.assertRaisesRegex(ValueError, 'checkpoint differs'):
            rc.checkpoint(self.config, '3.0.0', UID, 'parent', cluster)

    def test_disabled_groups_are_skipped(self):
        inputs = copy.deepcopy(self.inputs)
        inputs['components']['backend']['enabled'] = False
        inputs['components']['foundation']['enabled'] = False
        self.assertEqual(rc.validate_selection(self.config, inputs), {'backend': [], 'frontend':['admin-portal'], 'foundation':[]})
        saved = copy.deepcopy(self.saved)
        saved['selected'] = rc.validate_selection(self.config, inputs)
        proof = rc.build_all(self.config, saved, UID, Cluster(saved, self.foundation), sleep=lambda _: None)
        self.assertEqual(set(proof['runs']), {'frontend'})

    def test_unknown_service_is_rejected_before_launch(self):
        self.inputs['components']['backend']['services'] = ['not-installed']
        with self.assertRaisesRegex(ValueError, 'Unknown, disabled'):
            rc.validate_selection(self.config, self.inputs)

    def test_child_parameter_tampering_is_rejected(self):
        expected = rc.child_spec(self.config, self.saved, 'backend', UID, 'devops')
        actual = copy.deepcopy(expected)
        actual['spec']['params'][0]['value'] = 'all'
        with self.assertRaises(ValueError):
            rc.verify_child(actual, expected)

    def test_combined_manifest_contains_exact_images_and_chart_and_one_pr(self):
        self.record_applications()
        captured = self.proof()
        result = rp.prepare(self.config, '2.0.0', UID, self.f.API, captured=captured)
        text = self.f.git(self.f.release, 'show', 'release/proposals/'+UID+':'+result['manifest-path'])
        manifest = yaml.safe_load(text)
        self.assertEqual({c['component'] for c in manifest['changes']}, {'acl-service','admin-portal','3scale'})
        self.assertEqual(len(self.f.pr_calls), 1)
        self.assertEqual(self.f.git(self.f.release, 'rev-parse', 'ocp'), self.f.target)
        for c in manifest['changes']:
            if c['type'] == 'application':
                self.assertEqual(c['imageTag'], '1.0.0-rc.5')
                self.assertEqual(c['imageDigest'], 'sha256:'+'e'*64)
        self.assertEqual(rp.prepare(self.config, '2.0.0', UID, self.f.API, captured=captured), result)

    def test_manual_release_records_directly_on_ocp_without_pr_and_retries(self):
        self.record_applications()
        captured = self.proof()
        result = rp.prepare(self.config, '2.0.0', UID, self.f.API, captured=captured, direct=True)
        manifest = yaml.safe_load((self.f.release / result['manifest-path']).read_text())
        self.assertEqual(manifest['release']['workflow'], 'manual')
        self.assertEqual(manifest['release']['status'], 'gitops-updated')
        self.assertFalse(manifest['release']['deploymentVerified'])
        self.assertEqual(len(manifest['changes']), 3)
        self.assertEqual(self.f.pr_calls, [])
        self.assertEqual(result['pull-request-id'], '')
        self.assertEqual(self.f.git(self.f.release, 'rev-parse', 'HEAD'), result['manifest-commit'])
        self.assertEqual(rp.prepare(self.config, '2.0.0', UID, self.f.API, captured=captured, direct=True), result)
        self.assertEqual(self.f.pr_calls, [])

    def test_manual_release_rejects_uncommitted_seed_and_moved_inputs(self):
        self.record_applications()
        captured = self.proof()
        with self.assertRaisesRegex(ValueError, 'committed inputs'):
            rp.prepare(self.config, '2.0.0', UID, captured={**captured, 'seedTestInputs': True}, direct=True)
        (self.f.release / 'README.md').write_text('changed while building')
        self.f.git(self.f.release, 'add', '.')
        self.f.git(self.f.release, 'commit', '-qm', 'move ocp')
        with self.assertRaisesRegex(ValueError, 'changed during builds'):
            rp.prepare(self.config, '2.0.0', UID, self.f.API, captured=captured, direct=True)
        self.assertEqual(self.f.pr_calls, [])

    def test_wrong_application_digest_is_rejected(self):
        self.record_applications()
        path = self.f.remotes[self.f.urls['versioning']] / ('environments/preprod/runs/preprod/backend-'+BACK+'.yaml')
        record = yaml.safe_load(path.read_text())
        record['images']['acl-service']['digest'] = 'sha256:'+'f'*64
        path.write_text(yaml.safe_dump(record))
        repo = path.parents[4]
        self.f.git(repo, 'add', '.')
        self.f.git(repo, 'commit', '-qm', 'bad record fixture')
        with self.assertRaisesRegex(ValueError, 'image differs'):
            rc.collect_combined(self.config, self.inputs, self.f.target, self.saved['inputsHash'], [], self.proof())

    def test_prepare_stages_test_inputs_and_manifest_in_one_proposal_without_manual_commit(self):
        self.config['seedTestInputs'] = True
        original = {'release': {'type': 'normal', 'initialBaseline': True, 'databaseDependency': True},
                    'changes': [{'type': 'application-foundation', 'component': '3scale'}], 'notes': 'preserve customer fields'}
        (self.f.release / 'release-inputs.yaml').write_text(yaml.safe_dump(original))
        self.f.git(self.f.release, 'add', '.')
        self.f.git(self.f.release, 'commit', '-qm', 'existing customer input')
        old_head = self.f.git(self.f.release, 'rev-parse', 'HEAD')
        seed = ROOT / 'config/release/seed/release-inputs.yaml'
        cluster = Cluster(self.saved, self.foundation)
        saved = rc.checkpoint(self.config, '2.0.0', UID, 'parent', cluster, seed_path=seed)
        self.assertEqual(saved['selected'], {'backend':['acl-service'], 'frontend':['admin-portal'], 'foundation':['3scale']})
        self.record_applications()
        captured = rc.build_all(self.config, saved, UID, cluster, sleep=lambda _: None)
        result = rp.prepare(self.config, '2.0.0', UID, self.f.API, seed_path=seed, captured=captured)
        proposed = yaml.safe_load(self.f.git(self.f.release, 'show', 'release/proposals/'+UID+':release-inputs.yaml'))
        self.assertEqual(proposed['notes'], 'preserve customer fields')
        self.assertTrue(proposed['release']['databaseDependency'])
        self.assertNotIn('changes', proposed)
        self.assertEqual(proposed['components']['backend']['services'], ['acl-service'])
        self.assertEqual(self.f.git(self.f.release, 'rev-parse', 'ocp'), old_head)
        manifest = yaml.safe_load(self.f.git(self.f.release, 'show', 'release/proposals/'+UID+':'+result['manifest-path']))
        self.assertEqual(manifest['inputs']['origin'], 'proposal')
        self.assertEqual(manifest['inputs']['baseCommit'], old_head)
        self.assertEqual(manifest['inputs']['sha256'], rp.fingerprint(proposed))
        self.assertEqual(rp.prepare(self.config, '2.0.0', UID, self.f.API, seed_path=seed, captured=captured), result)

    def test_readme_only_repository_needs_no_manual_input_commit(self):
        self.config['seedTestInputs'] = True
        self.f.git(self.f.release, 'rm', 'release-inputs.yaml')
        self.f.git(self.f.release, 'commit', '-qm', 'README only')
        cluster = Cluster(self.saved, self.foundation)
        saved = rc.checkpoint(self.config, '2.0.0', UID, 'parent', cluster,
                              seed_path=ROOT / 'config/release/seed/release-inputs.yaml')
        self.assertEqual(set(k for k, v in saved['selected'].items() if v), {'backend','frontend','foundation'})
        self.assertFalse((self.f.release / 'release-inputs.yaml').exists())

    def test_editing_ocp_during_builds_blocks_proposal(self):
        captured = self.proof()
        (self.f.release / 'README.md').write_text('changed during build')
        self.f.git(self.f.release, 'add', '.')
        self.f.git(self.f.release, 'commit', '-qm', 'concurrent ocp change')
        with self.assertRaisesRegex(ValueError, 'ocp branch changed'):
            rp.prepare(self.config, '2.0.0', UID, self.f.API, captured=captured)


if __name__ == '__main__':
    unittest.main()
