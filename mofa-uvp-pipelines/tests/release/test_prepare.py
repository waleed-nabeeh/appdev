"""Local Git integration tests; Azure PR calls are mocked, never sent."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'pipelines/chart/files'))
import foundation_versioning as fv
import release_prepare as rp


class PrepareTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.remotes = {}
        self.urls = {key: 'https://azure.invalid/Org/Project/_git/' + key for key in ('release', 'versioning', 'source', 'gitops')}
        for key, branch in (('release', 'ocp'), ('versioning', 'master'), ('source', 'dev'), ('gitops', 'ocp-preprod')):
            repo = self.root / key
            repo.mkdir()
            self.remotes[self.urls[key]] = repo
            self.git(repo, 'init', '-q', '-b', branch)
            self.git(repo, 'config', 'user.name', 'Test')
            self.git(repo, 'config', 'user.email', 'test@example.invalid')
            self.git(repo, 'config', 'receive.denyCurrentBranch', 'updateInstead')
            (repo / 'README.md').write_text('preserve ' + key)
            self.git(repo, 'add', '.')
            self.git(repo, 'commit', '-qm', 'seed')
        self.inputs = {'release': {'type': 'normal', 'initialBaseline': True, 'databaseDependency': False},
                       'changes': [{'type': 'application-foundation', 'component': '3scale'}]}
        self.release = self.remotes[self.urls['release']]
        (self.release / 'release-inputs.yaml').write_text(yaml.safe_dump(self.inputs))
        self.git(self.release, 'add', '.')
        self.git(self.release, 'commit', '-qm', 'inputs')
        self.target = self.git(self.release, 'rev-parse', 'HEAD')
        self.source = self.remotes[self.urls['source']]
        self.source_commit = self.git(self.source, 'rev-parse', 'HEAD')
        self.gitops = self.remotes[self.urls['gitops']]
        values = self.gitops / 'envs/preprod'
        values.mkdir(parents=True)
        for name in ('values.yaml', 'openapi.yaml', 'vault-inventory.yaml'):
            (values / name).write_text('{}\n')
        self.git(self.gitops, 'add', '.')
        self.git(self.gitops, 'commit', '-qm', 'values')
        self.c = {'sourceRepository': self.urls['source'], 'sourceRevision': 'dev', 'gitopsRepository': self.urls['gitops'],
                  'branch': 'ocp-preprod', 'valuesDirectory': 'envs/preprod', 'registry': 'oci://registry.invalid/charts'}
        self.config = {'repository': self.urls['release'], 'revision': 'ocp', 'inputsFile': 'release-inputs.yaml',
                       'foundationVersioning': {'repository': self.urls['versioning'], 'revision': 'master', 'directory': 'foundation'},
                       'threeScale': self.c, 'apiVersion': '6.0', 'reviewers': []}
        self.artifact = fv.artifact(self.c['registry'], 'threescale-crs', '1.2.3', 'sha256:'+'a'*64,
                                    self.urls['source'], self.source_commit)
        self.snapshot = {'schemaVersion': 1, 'status': 'gitops-updated', 'artifact': self.artifact,
                         'sourceRepository': self.urls['source'], 'sourceCommit': self.source_commit,
                         'target': {k: self.c[k] for k in ('gitopsRepository', 'branch', 'valuesDirectory')}, 'files': fv.files(values)}
        self.snapshot_key = fv.configuration_key(self.c, self.git(self.gitops, 'rev-parse', 'HEAD'))
        self.local_catalog(self.config['foundationVersioning']).write({fv.chart_key(self.artifact): self.artifact,
                                                                     self.snapshot_key: self.snapshot})
        self.pr_calls = []
        self.api_fail = False
        owner = self
        class API:
            def __init__(self, *args):
                pass
            def proposal(self, *args):
                owner.pr_calls.append(args)
                if owner.api_fail:
                    raise ValueError('simulated API failure')
                return 42
        self.API = API
        self.original_release_class = rp.ReleaseCatalog
        self.patches = [patch.object(rp, 'transport', side_effect=lambda url, branch: self.local_catalog({'repository': url, 'revision': branch})),
                        patch.object(rp, 'Catalog', side_effect=self.local_catalog),
                        patch.object(rp, 'ReleaseCatalog', side_effect=lambda config: self.local_catalog(config, self.original_release_class))]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.temp.cleanup()

    def git(self, directory, *args):
        return subprocess.run(['git', *args], cwd=directory, text=True, capture_output=True, check=True).stdout.strip()

    def local_catalog(self, config, cls=fv.Catalog):
        store = object.__new__(cls)
        store.config = config
        store.url = str(self.remotes[config['repository']])
        store.directory = config.get('directory', 'foundation')
        store.env = dict(os.environ, GIT_TERMINAL_PROMPT='0')
        return store

    def prepare(self, run='run-123'):
        return rp.prepare(self.config, '2.0.0', run, self.API)

    def test_initialize_inputs_commits_once_and_preserves_existing_selection(self):
        seed = self.root / 'seed.yaml'
        seed.write_text(yaml.safe_dump(self.inputs))
        # Existing inputs remain byte-for-byte unchanged; no Azure API is used.
        before = (self.release / 'release-inputs.yaml').read_bytes()
        result = rp.initialize_inputs(self.config, seed)
        self.assertEqual(result['inputs-commit'], self.target)
        self.assertEqual((self.release / 'release-inputs.yaml').read_bytes(), before)
        self.git(self.release, 'rm', 'release-inputs.yaml')
        self.git(self.release, 'commit', '-qm', 'remove input for bootstrap')
        result = rp.initialize_inputs(self.config, seed)
        self.assertEqual(result['inputs-path'], 'release-inputs.yaml')
        self.assertEqual(yaml.safe_load((self.release / 'release-inputs.yaml').read_text()), self.inputs)
        self.assertEqual((self.release / 'README.md').read_text(), 'preserve release')
        self.assertEqual(rp.initialize_inputs(self.config, seed), result)
        self.assertEqual(self.pr_calls, [])

    def test_initialize_rejects_wrong_branch_and_invalid_existing_input(self):
        seed = self.root / 'seed.yaml'
        seed.write_text(yaml.safe_dump(self.inputs))
        with self.assertRaisesRegex(ValueError, 'only.*ocp'):
            rp.initialize_inputs({**self.config, 'revision': 'master'}, seed)
        (self.release / 'release-inputs.yaml').write_text('components: {}')
        self.git(self.release, 'add', '.')
        self.git(self.release, 'commit', '-qm', 'invalid input')
        with self.assertRaises(ValueError):
            rp.initialize_inputs(self.config, seed)

    def test_proposal_is_pinned_retryable_and_does_not_change_target_or_gitops(self):
        gitops_before = self.git(self.gitops, 'rev-parse', 'HEAD')
        first = self.prepare()
        second = self.prepare()
        self.assertEqual(first, second)
        self.assertEqual(first['release-version'], '2.0.0-rc.1')
        self.assertEqual(self.git(self.release, 'rev-parse', 'ocp'), self.target)
        self.assertEqual(self.git(self.gitops, 'rev-parse', 'HEAD'), gitops_before)
        manifest = yaml.safe_load(self.git(self.release, 'show', 'release/proposals/run-123:' + first['manifest-path']))
        self.assertEqual(manifest['changes'][0]['source']['commit'], self.source_commit)
        self.assertEqual(manifest['changes'][0]['chartDigest'], self.artifact['digest'])
        self.assertTrue(manifest['release']['initialBaseline'])
        self.assertEqual((self.release / 'README.md').read_text(), 'preserve release')
        self.assertEqual(self.pr_calls[0][:2], ('refs/heads/release/proposals/run-123', 'refs/heads/ocp'))

    def test_readme_only_repository_seeds_inputs_in_proposal(self):
        self.git(self.release, 'rm', 'release-inputs.yaml')
        self.git(self.release, 'commit', '-qm', 'README only fixture')
        seed = self.root / 'foundation-seed.yaml'
        seed.write_text(yaml.safe_dump(self.inputs))
        result = rp.prepare(self.config, '2.0.0', 'seed-run', self.API, seed)
        self.assertFalse((self.release / 'release-inputs.yaml').exists())
        proposed = self.git(self.release, 'show', 'release/proposals/seed-run:release-inputs.yaml')
        self.assertEqual(yaml.safe_load(proposed), self.inputs)
        self.assertEqual(result['release-version'], '2.0.0-rc.1')

    def test_competing_release_reservation_gets_a_distinct_rc(self):
        config = {**self.config['foundationVersioning'], 'directory': 'releases'}
        store = self.local_catalog(config, self.original_release_class)
        competing = self.local_catalog(config, self.original_release_class)
        original = store.git
        raced = []
        draft = {'release': {'initialBaseline': True}}
        def race(directory, *args, **kwargs):
            if args[0] == 'push' and not raced:
                raced.append(True)
                competing.reserve('other-run', '2.0.0', draft)
            return original(directory, *args, **kwargs)
        store.git = race
        record = store.reserve('my-run', '2.0.0', draft)
        self.assertEqual(record['manifest']['release']['id'], '2.0.0-rc.2')
        self.assertEqual(competing.request('other-run')['manifest']['release']['id'], '2.0.0-rc.1')

    def test_new_run_reserves_next_candidate(self):
        self.assertEqual(self.prepare('first')['release-version'], '2.0.0-rc.1')
        self.assertEqual(self.prepare('second')['release-version'], '2.0.0-rc.2')

    def test_pr_failure_retries_same_branch_manifest_and_candidate(self):
        self.api_fail = True
        with self.assertRaisesRegex(ValueError, 'API failure'):
            self.prepare()
        head = self.git(self.release, 'rev-parse', 'release/proposals/run-123')
        self.api_fail = False
        result = self.prepare()
        self.assertEqual(result['manifest-commit'], head)
        self.assertEqual(result['release-version'], '2.0.0-rc.1')

    def test_source_movement_is_rejected_before_reservation(self):
        (self.source / 'new.txt').write_text('unpublished')
        self.git(self.source, 'add', '.')
        self.git(self.source, 'commit', '-qm', 'unpublished')
        with self.assertRaisesRegex(ValueError, 'Source branch moved'):
            self.prepare()
        self.assertEqual(self.pr_calls, [])

    def test_input_validation_rejects_application_and_non_initial_flow(self):
        for change in ({'release': {'initialBaseline': False}}, {'changes': [{'type': 'application', 'component': 'backend'}]}):
            with self.assertRaises(ValueError):
                rp.collect(self.config, {**self.inputs, **change}, self.target, 'hash')

    def test_manual_gitops_edit_without_record_is_rejected(self):
        (self.gitops / 'envs/preprod/values.yaml').write_text('changed: true\n')
        self.git(self.gitops, 'add', '.')
        self.git(self.gitops, 'commit', '-qm', 'manual')
        with self.assertRaisesRegex(ValueError, 'record is missing'):
            self.prepare()

    def test_missing_configuration_source_provenance_is_rejected(self):
        del self.snapshot['sourceCommit']
        repo = self.remotes[self.urls['versioning']]
        path = repo / 'foundation' / self.snapshot_key
        path.write_text(yaml.safe_dump(self.snapshot))
        self.git(repo, 'add', '.')
        self.git(repo, 'commit', '-qm', 'old record fixture')
        with self.assertRaisesRegex(ValueError, 'provenance is missing'):
            self.prepare()

    def test_sql_scripts_set_database_dependency_without_executing_them(self):
        (self.release / 'database.sql').write_text('SELECT 1;')
        self.git(self.release, 'add', '.')
        self.git(self.release, 'commit', '-qm', 'database dependency')
        result = self.prepare()
        manifest = yaml.safe_load(self.git(self.release, 'show', 'release/proposals/run-123:' + result['manifest-path']))
        self.assertTrue(manifest['release']['databaseDependency'])
        self.assertEqual(manifest['release']['databaseScripts'], ['database.sql'])

    def test_business_version_is_required(self):
        with self.assertRaisesRegex(ValueError, 'agreed product'):
            rp.prepare(self.config, '', 'run', self.API)


class AzureTest(unittest.TestCase):
    def test_rest_credentials_match_the_exact_release_repository(self):
        from types import SimpleNamespace
        url = 'https://azure.invalid/Org/Project/_git/releases'
        transport = SimpleNamespace(url=url, env={'GIT_CONFIG_COUNT': '2',
            'GIT_CONFIG_KEY_0': 'http.https://other.invalid/.extraHeader',
            'GIT_CONFIG_VALUE_0': 'Authorization: Basic wrong-fixture',
            'GIT_CONFIG_KEY_1': 'http.' + url + '.extraHeader',
            'GIT_CONFIG_VALUE_1': 'Authorization: Basic correct-fixture'})
        api = rp.Azure(transport)
        self.assertEqual(api.headers['Authorization'], 'Basic correct-fixture')
        self.assertEqual(api.api_version, '6.0')

    def test_pr_lookup_and_creation_do_not_set_votes_or_autocomplete(self):
        api = object.__new__(rp.Azure)
        responses = [{'value': []}, {'pullRequestId': 7, 'sourceRefName': 'refs/heads/proposal',
                     'targetRefName': 'refs/heads/ocp', 'status': 'active'}]
        with patch.object(api, 'call', side_effect=responses) as call:
            self.assertEqual(api.proposal('refs/heads/proposal', 'refs/heads/ocp', '2.0.0-rc.1', 'release.yaml', []), 7)
            body = call.call_args.args[2]
            self.assertNotIn('autoCompleteSetBy', body)
            self.assertNotIn('completionOptions', body)
            self.assertEqual(body['reviewers'], [])

    def test_paths_reject_escape_and_symlinks(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaises(ValueError):
                rp.safe_path(root, '../escape')
            (root / 'linked').symlink_to(root.parent)
            with self.assertRaises(ValueError):
                rp.safe_path(root, 'linked/escape')


class ProjectedConfigTest(unittest.TestCase):
    def test_kubernetes_configmap_symlinks_are_accepted_only_in_trusted_mount(self):
        with tempfile.TemporaryDirectory() as directory:
            mount = Path(directory)
            data = mount / '..2026_12_10'
            data.mkdir()
            (data / 'config.yaml').write_text('revision: ocp\n')
            (mount / '..data').symlink_to(data.name)
            key = mount / 'config.yaml'
            key.symlink_to('..data/config.yaml')
            with self.assertRaisesRegex(ValueError, 'unsafe'):
                rp.read_yaml(key)  # Repository files retain the original restriction.
            self.assertEqual(rp.read_yaml(key, projected_root=mount), {'revision': 'ocp'})

    def test_projected_config_cannot_escape_mount(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            mount = root / 'mount'
            mount.mkdir()
            (root / 'outside.yaml').write_text('revision: wrong\n')
            (mount / 'config.yaml').symlink_to('../outside.yaml')
            with self.assertRaisesRegex(ValueError, 'escapes'):
                rp.read_yaml(mount / 'config.yaml', projected_root=mount)

    def test_size_limit_applies_to_projected_target(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'target.yaml').write_text('x' * (1024 * 1024 + 1))
            (root / 'config.yaml').symlink_to('target.yaml')
            with self.assertRaisesRegex(ValueError, 'exceeds'):
                rp.read_yaml(root / 'config.yaml', projected_root=root)


if __name__ == '__main__':
    unittest.main()
