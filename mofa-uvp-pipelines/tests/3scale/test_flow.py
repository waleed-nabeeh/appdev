"""Transport-mocked flow tests. Source-owned test suites run separately against their real tools."""
import importlib.util
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("threescale_ci", ROOT / "pipelines/chart/files/threescale-ci.py")
ci = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ci)


class FlowTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.work = self.root / "work"
        self.work.mkdir()
        self.source = self.work / "source"
        self.source.mkdir()
        self.git(self.source, "init", "-q")
        self.git(self.source, "config", "user.name", "Test")
        self.git(self.source, "config", "user.email", "test@example.invalid")
        ci.save(self.source / "charts/threescale-crs/Chart.yaml", {"apiVersion": "v2", "name": "threescale-crs", "version": "1.2.1"})
        self.git(self.source, "add", ".")
        self.git(self.source, "commit", "-qm", "source")
        self.remote = self.root / "remote"
        self.remote.mkdir()
        self.git(self.remote, "init", "-q", "-b", "preprod")
        self.git(self.remote, "config", "user.name", "Test")
        self.git(self.remote, "config", "user.email", "test@example.invalid")
        self.git(self.remote, "config", "receive.denyCurrentBranch", "updateInstead")
        self.config = {"argocd": {"enabled": True}, "environment": "preprod", "branch": "preprod", "valuesDirectory": "envs/preprod",
                       "applicationFile": "applications/3scale.yaml", "applicationName": "mofa-3scale-preprod",
                       "argocdNamespace": "visa-argocd", "releaseName": "mofa-3scale-preprod",
                       "gitopsRepository": "https://git.example.invalid/3scale-gitops", "registry": "oci://registry.example.invalid/charts"}
        self.app = {"apiVersion": "argoproj.io/v1alpha1", "kind": "Application",
                    "metadata": {"name": "mofa-3scale-preprod", "namespace": "visa-argocd"},
                    "spec": {"project": "existing-project", "destination": {"namespace": "existing-preprod", "server": "https://cluster.example.invalid"},
                             "source": {"repoURL": self.config["gitopsRepository"], "targetRevision": "preprod", "path": "charts/threescale-crs",
                                        "helm": {"valueFiles": ["../../envs/preprod/values.yaml", "../../envs/preprod/openapi.yaml"]}},
                             "syncPolicy": {"syncOptions": ["PruneLast=true"]}}}
        ci.save(self.remote / self.config["applicationFile"], self.app)
        ci.save(self.remote / "envs/preprod/values.yaml", {"old": True})
        ci.save(self.remote / "envs/preprod/openapi.yaml", {})
        ci.save(self.remote / "charts/threescale-crs/Chart.yaml", {"name": "threescale-crs", "version": "1.2.0"})
        (self.remote / "unrelated.txt").write_text("keep")
        self.commit_remote()
        self.flow = ci.Flow(self.config, self.work)
        original_git = self.flow.git

        def local_git(*args, **kwargs):
            args = [str(self.remote) if a == self.config["gitopsRepository"] else a for a in args]
            return original_git(*args, **kwargs)
        self.flow.git = local_git
        self.calls = []
        self.real_run = ci.run
        self.mock = patch.object(ci, "run", side_effect=self.command)
        self.runner = self.mock.start()

    def tearDown(self):
        self.mock.stop()
        self.temp.cleanup()

    def git(self, directory, *args):
        result = subprocess.run(["git", *args], cwd=directory, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def commit_remote(self):
        self.git(self.remote, "add", ".")
        self.git(self.remote, "commit", "-qm", "baseline")

    def command(self, args, **kwargs):
        self.calls.append([str(a) for a in args])
        if args[0] == "git":
            return self.real_run(args, **kwargs)
        if args[:2] == ["helm", "template"]:
            return "apiVersion: v1\nkind: ConfigMap\nmetadata: {name: old}"
        if args[:2] == ["helm", "package"]:
            return self.real_run(args, **kwargs)
        if args[:2] == ["helm", "push"]:
            return "Digest: sha256:" + "a" * 64
        if args[:2] == ["python3", "values/tools/build.py"]:
            out = Path(args[args.index("--out") + 1])
            for name in ("values.yaml", "openapi.yaml", "vault-inventory.yaml"):
                ci.save(out / name, {"generated": name})
        return ""

    def prepare(self, mode="publish", first=False):
        self.flow.prepare(mode, first)

    def test_source_origin_check_trusts_only_workspace_for_different_container_owner(self):
        url = 'https://git.example.invalid/3scale-source'
        self.config['sourceRepository'] = url
        self.git(self.source,'config','remote.origin.url',url)
        with patch.dict(os.environ,{'GIT_TEST_ASSUME_DIFFERENT_OWNER':'true'}):
            raw = subprocess.run(['git','config','--get','remote.origin.url'],cwd=self.source,
                                 text=True,capture_output=True)
            self.assertEqual(raw.returncode,1)
            self.assertEqual(raw.stderr,'')
            self.flow.check_source_repository()
        command = next(c for c in self.calls if 'remote.origin.url' in c)
        self.assertIn('safe.directory='+str(self.source.resolve()),command)
        self.assertNotIn('safe.directory=*',command)

    def test_source_origin_check_rejects_another_repository(self):
        self.config['sourceRepository'] = 'https://git.example.invalid/expected-source'
        self.git(self.source,'config','remote.origin.url','https://git.example.invalid/another-source')
        with self.assertRaisesRegex(ValueError,'repository differs'):
            self.flow.check_source_repository()

    def approved_input(self):
        import hashlib
        self.config['sourceRepository'] = 'https://git.example.invalid/3scale-source'
        self.config['argocd']['enabled'] = False
        for name in ('values.yaml', 'openapi.yaml', 'vault-inventory.yaml'):
            ci.save(self.remote / 'envs/preprod' / name, {'generated': name})
        self.commit_remote()
        return {'type':'application-foundation', 'component':'3scale', 'chart':'threescale-crs',
                'registry':self.config['registry'], 'chartVersion':'1.2.1', 'chartDigest':'sha256:'+'a'*64,
                'source':{'repository':self.config['sourceRepository'], 'branch':'dev',
                          'commit':self.git(self.source, 'rev-parse', 'HEAD')},
                'configuration':{'repository':self.config['gitopsRepository'], 'branch':'preprod',
                     'directory':'envs/preprod', 'commit':self.git(self.remote, 'rev-parse','HEAD'),
                     'files':{name:hashlib.sha256((self.remote/'envs/preprod'/name).read_bytes()).hexdigest()
                              for name in ('values.yaml','openapi.yaml','vault-inventory.yaml')}}}

    def test_approved_source_plan_generates_publishes_and_updates_after_approval(self):
        approved = self.approved_input()
        approved.pop('chartDigest')
        approved['buildAfterApproval'] = True
        def changed(args, **kwargs):
            result = self.command(args, **kwargs)
            if args[:2] == ['python3','values/tools/build.py']:
                ci.save(self.flow.out/'values.yaml', {'newSourceOutput':True})
            return result
        self.runner.side_effect = changed
        with patch.dict(os.environ, {'APPROVED_FOUNDATION':json.dumps(approved)}):
            self.prepare()
        original = subprocess.run
        def missing_chart(args, **kwargs):
            if args[:2] == ['helm','pull']:
                return subprocess.CompletedProcess(args,1,'','404 not found')
            return original(args, **kwargs)
        with patch.object(subprocess,'run',side_effect=missing_chart):
            self.flow.publish()
        self.assertTrue(any(c[:2] == ['helm','push'] for c in self.calls))
        self.flow.update()
        self.assertEqual(ci.load(self.remote/'envs/preprod/values.yaml'),{'newSourceOutput':True})
        self.assertNotEqual(self.flow.state['gitopsCommit'],approved['configuration']['commit'])
        self.assertEqual(self.flow.state['chartDigest'],'sha256:'+'a'*64)

    def test_approved_source_plan_still_rejects_changed_gitops_baseline(self):
        approved = self.approved_input()
        approved.pop('chartDigest')
        approved['buildAfterApproval'] = True
        ci.save(self.remote/'envs/preprod/values.yaml',{'moved':True})
        self.commit_remote()
        with patch.dict(os.environ, {'APPROVED_FOUNDATION':json.dumps(approved)}):
            with self.assertRaisesRegex(ValueError,'baseline differs'):
                self.prepare()
        self.assertFalse(any(c[:2] == ['helm','push'] for c in self.calls))

    def test_approved_replay_checks_source_baseline_and_generated_files(self):
        approved = self.approved_input()
        with patch.dict(os.environ, {'APPROVED_FOUNDATION':json.dumps(approved)}):
            self.prepare()
        self.assertEqual(self.flow.state['approvedFoundation'], approved)
        self.assertEqual(self.git(self.remote,'rev-parse','HEAD'), approved['configuration']['commit'])
        self.assertIn(['python3','values/tests/run_tests.py'], self.calls)

    def test_approved_replay_rejects_wrong_source_or_chart_before_build(self):
        import copy
        approved = self.approved_input()
        variants = []
        wrong = copy.deepcopy(approved); wrong['source']['commit'] = '0'*40; variants.append(wrong)
        wrong = copy.deepcopy(approved); wrong['chartVersion'] = '9.9.9'; variants.append(wrong)
        wrong = copy.deepcopy(approved); wrong['configuration']['commit'] = '0'*40; variants.append(wrong)
        for wrong in variants:
            if self.flow.gitops.exists():
                shutil.rmtree(self.flow.gitops)
            with self.subTest(wrong=wrong), patch.dict(os.environ, {'APPROVED_FOUNDATION':json.dumps(wrong)}):
                with self.assertRaises(ValueError):
                    self.prepare()
        self.assertFalse(any(c[:2]==['helm','push'] for c in self.calls))
        self.assertNotIn(['python3','values/tests/run_tests.py'], self.calls)

    def test_approved_replay_rejects_generated_changes_before_publication(self):
        approved = self.approved_input()
        def changed(args, **kwargs):
            result = self.command(args, **kwargs)
            if args[:2] == ['python3','values/tools/build.py']:
                ci.save(self.flow.out/'values.yaml', {'unapproved':True})
            return result
        self.runner.side_effect = changed
        with patch.dict(os.environ, {'APPROVED_FOUNDATION':json.dumps(approved)}):
            with self.assertRaisesRegex(ValueError, 'configuration differs'):
                self.prepare()
        self.assertFalse(any(c[:2]==['helm','push'] for c in self.calls))
        self.assertEqual(self.git(self.remote,'rev-parse','HEAD'), approved['configuration']['commit'])

    def test_approved_replay_never_publishes_missing_chart(self):
        approved = self.approved_input()
        self.flow.state = {'mode':'publish','chartVersion':'1.2.1','approvedFoundation':approved}
        original = subprocess.run
        def pull(args, **kwargs):
            if args[:2] == ['helm','pull']:
                return subprocess.CompletedProcess(args,1,'','404 not found')
            return original(args, **kwargs)
        with patch.object(subprocess,'run',side_effect=pull):
            with self.assertRaisesRegex(ValueError, 'cannot publish a replacement'):
                self.flow.publish()
        self.assertFalse(any(c[:2]==['helm','push'] for c in self.calls))

    def test_approved_publish_reuses_only_the_matching_digest(self):
        approved = self.approved_input()
        original = subprocess.run
        for digest in ('sha256:'+'b'*64, approved['chartDigest']):
            for folder in ('threescale-package','existing-chart'):
                shutil.rmtree(self.work/folder, ignore_errors=True)
            self.flow.state = {'mode':'publish','chartVersion':'1.2.1','approvedFoundation':approved}
            def pull(args, **kwargs):
                if args[:2] == ['helm','pull']:
                    shutil.copy2(self.work/'threescale-package/threescale-crs-1.2.1.tgz', self.work/'existing-chart')
                    return subprocess.CompletedProcess(args,0,'Digest: '+digest,'')
                return original(args, **kwargs)
            with self.subTest(digest=digest), patch.object(subprocess,'run',side_effect=pull):
                if digest == approved['chartDigest']:
                    self.flow.publish()
                    self.assertEqual(self.flow.state['chartDigest'], digest)
                else:
                    with self.assertRaisesRegex(ValueError, 'digest differs'):
                        self.flow.publish()
        self.assertFalse(any(c[:2]==['helm','push'] for c in self.calls))

    def test_approved_update_is_idempotent_and_cannot_change_remote_files(self):
        approved = self.approved_input()
        with patch.dict(os.environ, {'APPROVED_FOUNDATION':json.dumps(approved)}):
            self.prepare()
        self.flow.catalog_enabled = lambda: True
        self.flow.state.update(chartDigest=approved['chartDigest'], versioningPublicationCommit='f'*40,
                              baselineArtifact={'version':approved['chartVersion'],'digest':approved['chartDigest']},
                              baselineSourceCommit=approved['source']['commit'])
        self.flow.update()
        self.assertEqual(self.flow.state['gitopsCommit'], approved['configuration']['commit'])
        ci.save(self.flow.out/'values.yaml', {'unapproved':True})
        with self.assertRaisesRegex(ValueError, 'would alter the approved'):
            self.flow.update()
        self.assertEqual(self.git(self.remote,'rev-parse','HEAD'), approved['configuration']['commit'])

    def test_validation_does_not_write_and_runs_both_suites_and_baseline(self):
        before = self.git(self.remote, "rev-parse", "HEAD")
        self.prepare("validate")
        self.flow.publish()
        self.flow.update()
        self.flow.sync(False)
        self.assertEqual(before, self.git(self.remote, "rev-parse", "HEAD"))
        self.assertIn(["python3", "values/tests/run_tests.py"], self.calls)
        self.assertIn(["bash", "charts/threescale-crs/tests/run.sh"], self.calls)
        build = next(c for c in self.calls if c[:2] == ["python3", "values/tools/build.py"])
        self.assertIn("--baseline", build)
        self.assertFalse(any(c[:2] == ["helm", "push"] for c in self.calls))

    def test_publish_updates_selected_values_and_preserves_destination(self):
        self.prepare()
        self.flow.state["chartDigest"] = "sha256:" + "a" * 64
        self.flow.update()
        result = ci.load(self.remote / self.config["applicationFile"])
        self.assertEqual(result["spec"]["destination"], self.app["spec"]["destination"])
        self.assertEqual(result["spec"]["project"], "existing-project")
        self.assertEqual(result["spec"]["sources"][1]["targetRevision"], "preprod")
        self.assertEqual(result["spec"]["sources"][0]["helm"]["valueFiles"],
                         ["$values/envs/preprod/values.yaml", "$values/envs/preprod/openapi.yaml"])
        self.assertEqual((self.remote / "unrelated.txt").read_text(), "keep")
        self.assertFalse((self.remote / "envs/dev").exists())
        self.assertNotIn("source", result["spec"])

    def test_concurrent_branch_change_fails_without_force_push(self):
        self.prepare()
        (self.remote / "unrelated.txt").write_text("new")
        self.commit_remote()
        self.flow.state["chartDigest"] = "sha256:" + "a" * 64
        with self.assertRaisesRegex(ValueError, "branch changed"):
            self.flow.update()
        self.assertEqual((self.remote / "unrelated.txt").read_text(), "new")

    def test_missing_baseline_requires_explicit_first_deployment(self):
        shutil.rmtree(self.remote / "envs/preprod")
        self.commit_remote()
        with self.assertRaisesRegex(ValueError, "first-deployment"):
            self.prepare()

    def test_explicit_first_deployment_does_not_use_baseline(self):
        shutil.rmtree(self.remote / "envs/preprod")
        self.commit_remote()
        self.prepare(first=True)
        build = next(c for c in self.calls if c[:2] == ["python3", "values/tools/build.py"])
        self.assertNotIn("--baseline", build)

    def test_first_deployment_does_not_bypass_incomplete_baseline(self):
        (self.remote / "envs/preprod/openapi.yaml").unlink()
        self.commit_remote()
        with self.assertRaisesRegex(ValueError, "openapi.yaml"):
            self.prepare(first=True)

    def test_gate_failure_blocks_all_writes(self):
        def gate(args, **kwargs):
            if args[:2] == ["python3", "values/tools/build.py"]:
                raise ValueError("unapproved deletion")
            return self.command(args, **kwargs)
        self.runner.side_effect = gate
        with self.assertRaisesRegex(ValueError, "unapproved deletion"):
            self.prepare()
        self.assertFalse(any(c[:2] == ["helm", "push"] for c in self.calls))

    def test_publish_requires_application_mapping(self):
        self.config["applicationFile"] = ""
        with self.assertRaisesRegex(ValueError, "Application file"):
            self.prepare()

    def test_publish_with_argo_disabled_updates_only_environment_files(self):
        self.config['argocd']['enabled'] = False
        self.config['applicationFile'] = ''
        self.config['branch'] = 'ocp-preprod'
        original_preprod = self.git(self.remote, 'rev-parse', 'refs/heads/preprod')
        self.git(self.remote, 'checkout', '-qb', 'ocp-preprod')
        original = (self.remote / 'applications/3scale.yaml').read_bytes()
        self.prepare()
        self.flow.state['chartDigest'] = 'sha256:' + 'a' * 64
        self.flow.update()
        self.flow.sync(False)
        self.assertEqual((self.remote / 'applications/3scale.yaml').read_bytes(), original)
        self.assertNotIn('application', self.flow.state)
        self.assertTrue((self.remote / 'envs/preprod/release.yaml').is_file())
        self.assertEqual(self.git(self.remote, 'rev-parse', 'refs/heads/preprod'), original_preprod)
        self.assertFalse(any(call[0] == 'oc' for call in self.calls))
        with self.assertRaisesRegex(ValueError, 'disabled'):
            self.flow.sync(True)

    def test_dev_test_updates_do_not_change_other_environment_branches(self):
        for environment in ('dev', 'test'):
            with self.subTest(environment=environment):
                self.git(self.remote, 'checkout', 'preprod')
                self.git(self.remote, 'checkout', '-qb', environment)
                for name in ('values.yaml', 'openapi.yaml', 'vault-inventory.yaml'):
                    ci.save(self.remote / ('envs/' + environment) / name, {'environment': environment})
                self.commit_remote()
                before = {b:self.git(self.remote, 'rev-parse', b) for b in ('preprod', environment)}
                workspace = self.root / ('work-' + environment)
                workspace.mkdir()
                shutil.copytree(self.source, workspace / 'source')
                config = {**self.config, 'argocd': {'enabled':False}, 'environment':environment,
                          'branch':environment, 'valuesDirectory':'envs/' + environment}
                self.flow = ci.Flow(config, workspace)
                original = self.flow.git
                def local(*args, **kwargs):
                    return original(*[str(self.remote) if a == config['gitopsRepository'] else a for a in args], **kwargs)
                self.flow.git = local
                self.prepare()
                self.flow.state['chartDigest'] = 'sha256:' + 'a'*64
                self.flow.update()
                self.assertEqual(self.git(self.remote, 'rev-parse', 'preprod'), before['preprod'])
                self.assertNotEqual(self.git(self.remote, 'rev-parse', environment), before[environment])
                changed = self.git(self.remote, 'diff', '--name-only', before[environment], environment).splitlines()
                self.assertTrue(changed)
                self.assertTrue(all(path.startswith('envs/' + environment + '/') for path in changed))

    def test_argo_disabled_rejects_sync_before_any_publication(self):
        self.config['argocd']['enabled'] = False
        with patch.dict(os.environ, {'SYNC_ARGOCD': 'true'}), self.assertRaisesRegex(ValueError, 'disabled'):
            self.prepare()
        self.assertFalse(any(call[:2] == ['helm', 'push'] for call in self.calls))

    def test_unexpected_application_chart_or_values_are_rejected(self):
        source = self.app['spec']['source']
        for path, values in (('charts/unrelated', ['../../envs/preprod/values.yaml', '../../envs/preprod/openapi.yaml']),
                             ('charts/threescale-crs', ['../../envs/preprod/values.yaml', '../../envs/preprod/openapi.yaml', 'extra.yaml'])):
            with self.subTest(path=path, values=values):
                source['path'] = path
                source['helm']['valueFiles'] = values
                ci.save(self.remote / self.config['applicationFile'], self.app)
                self.commit_remote()
                with self.assertRaisesRegex(ValueError, 'source layout|values files'):
                    self.prepare()
                shutil.rmtree(self.flow.gitops)
                shutil.rmtree(self.flow.out)
                shutil.rmtree(self.work / 'threescale-baseline')

    def test_wrong_application_branch_fails(self):
        self.app["spec"]["source"]["targetRevision"] = "production"
        ci.save(self.remote / self.config["applicationFile"], self.app)
        self.commit_remote()
        with self.assertRaisesRegex(ValueError, "does not track"):
            self.prepare()

    def test_autosync_empty_object_is_enabled_and_rejected(self):
        self.app["spec"]["syncPolicy"]["automated"] = {}
        ci.save(self.remote / self.config["applicationFile"], self.app)
        self.commit_remote()
        with self.assertRaisesRegex(ValueError, "automatic synchronization"):
            self.prepare()

    def test_paths_cannot_escape_repository(self):
        for path in ("../outside", "/etc/passwd", "."):
            with self.assertRaises(ValueError):
                ci.relative(self.work, path)

    def test_cross_task_ownership_trust_is_limited_to_checkout_paths(self):
        self.prepare("validate")
        with patch.dict(os.environ, {"GIT_TEST_ASSUME_DIFFERENT_OWNER": "1"}):
            self.assertEqual(len(self.flow.git("rev-parse", "HEAD", cwd=self.source)), 40)
            self.assertEqual(len(self.flow.git("rev-parse", "HEAD")), 40)
            with self.assertRaisesRegex(ValueError, "ownership"):
                self.flow.git("rev-parse", "HEAD", cwd=self.remote)

    def test_git_diagnostics_name_operation_without_exposing_credentials(self):
        result = subprocess.CompletedProcess([], 128, "", "fatal: Authentication failed for https://user:private-token@git.example.invalid/repo")
        with patch.object(ci.subprocess, "run", return_value=result):
            with self.assertRaisesRegex(ValueError, "git clone failed.*authentication failed") as error:
                self.real_run(["git", "-c", "credential.helper=", "clone", "https://git.example.invalid/repo"], capture=True)
        self.assertNotIn("private-token", str(error.exception))
        self.assertNotIn("https://", str(error.exception))

    def test_git_uses_home_credentials_and_repository_configuration(self):
        home = self.root / "home"
        home.mkdir()
        (home / ".gitconfig").write_text(
            '[credential]\n\thelper = store\n\tuseHttpPath = true\n'
            '[credential "https://git.example.invalid"]\n\tusername = pipeline-test\n')
        (home / ".git-credentials").write_text(
            'https://pipeline-test:fixture-only@git.example.invalid/3scale-gitops\n')
        with patch.dict(os.environ, {"HOME": str(home), "GIT_TERMINAL_PROMPT": "0"}):
            self.assertEqual(self.flow.git("config", "--get", "credential.useHttpPath", cwd=self.source), "true")
            self.assertEqual(self.flow.git("config", "--get", "credential.helper", cwd=self.source), "store")
            self.assertEqual(self.flow.git("config", "--get-urlmatch", "credential.username",
                                           "https://git.example.invalid/another-repo", cwd=self.source), "pipeline-test")

    def test_access_debug_redacts_secrets_and_preserves_original_credentials(self):
        home = self.root / 'debug-home'
        home.mkdir()
        secret = 'fixture-sensitive-token'
        (home / '.git-credentials').write_text(secret)
        self.config['sourceRepository'] = 'https://git.example.invalid/source'
        calls = []
        def probe(args, **kwargs):
            calls.append(args)
            isolated = Path(kwargs['env']['HOME'])
            self.assertNotEqual(isolated, home)
            self.assertEqual((isolated / '.git-credentials').read_text(), secret)
            if 'ls-remote' in args:
                (isolated / '.git-credentials').unlink()
                return subprocess.CompletedProcess(args, 128, secret,
                    'Recv header: HTTP/1.1 401 Unauthorized\n'
                    'Recv header: WWW-Authenticate: Negotiate ' + secret + '\n'
                    'Recv header: WWW-Authenticate: Basic realm="' + secret + '"\n'
                    'Authorization: Basic ' + secret)
            if 'fill' in args:
                return subprocess.CompletedProcess(args, 0, 'username=fixture-user\npassword=' + secret, '')
            if 'credential.helper' in args:
                return subprocess.CompletedProcess(args, 0, 'store\n!' + secret, '')
            if 'credential.useHttpPath' in args:
                return subprocess.CompletedProcess(args, 0, secret, '')
            return subprocess.CompletedProcess(args, 0, secret, secret)
        output = io.StringIO()
        with patch.dict(os.environ, {'HOME': str(home)}), \
                patch.object(ci.subprocess, 'run', side_effect=probe), contextlib.redirect_stdout(output):
            self.flow.debug_git_access()
        log = output.getvalue()
        self.assertNotIn(secret, log)
        self.assertNotIn('fixture-user', log)
        self.assertNotIn('https://', log)
        self.assertEqual(log.count('HTTP-statuses=401 auth-challenges=basic,negotiate'), 2)
        self.assertEqual(log.count('username-present=True password-present=True'), 2)
        self.assertEqual((home / '.git-credentials').read_text(), secret)
        self.assertEqual(sum('ls-remote' in call for call in calls), 4)
        self.assertEqual(log.count('explicit-basic remote=failed'), 2)
        self.assertNotIn(ci.base64.b64encode(('fixture-user:' + secret).encode()).decode(), log)

    def test_access_debug_timeout_does_not_hide_original_clone_failure(self):
        home = self.root / 'debug-home'
        home.mkdir()
        output = io.StringIO()
        with patch.dict(os.environ, {'HOME': str(home)}), \
                patch.object(ci.subprocess, 'run', side_effect=subprocess.TimeoutExpired('git', 25)), \
                contextlib.redirect_stdout(output):
            self.flow.debug_git_access()
        self.assertIn('timed out', output.getvalue())

    def test_sync_off_never_calls_oc(self):
        self.flow.sync(False)
        self.assertFalse(any(c[0] == "oc" for c in self.calls))

    def test_sync_does_not_patch_a_different_application_spec(self):
        self.flow.state = {"mode": "publish", "application": self.app}
        self.runner.side_effect = lambda *a, **k: json.dumps({"spec": {"project": "wrong"}})
        with self.assertRaisesRegex(ValueError, "differs from Git"):
            self.flow.sync(True)

    def publish_transport(self, error=None, different=False):
        original = subprocess.run
        def transport(args, **kwargs):
            if args[:2] == ["helm", "pull"]:
                if error:
                    return subprocess.CompletedProcess(args, 1, "", error)
                folder = Path(args[args.index("--destination") + 1])
                package = self.work / "threescale-package/threescale-crs-1.2.1.tgz"
                shutil.copy2(package, folder / package.name)
                if different:
                    import tarfile, io
                    with tarfile.open(folder / package.name, "w:gz") as archive:
                        entry = tarfile.TarInfo("threescale-crs/Chart.yaml")
                        entry.size = 9
                        archive.addfile(entry, io.BytesIO(b"different"))
                return subprocess.CompletedProcess(args, 0, "", "Digest: sha256:" + "a" * 64)
            return original(args, **kwargs)
        return patch.object(ci.subprocess, "run", side_effect=transport)

    def test_existing_identical_chart_is_reused_without_push(self):
        self.prepare()
        with self.publish_transport():
            self.flow.publish()
        self.assertEqual(self.flow.state["chartDigest"], "sha256:" + "a" * 64)
        self.assertFalse(any(c[:2] == ["helm", "push"] for c in self.calls))

    def test_existing_version_with_other_content_is_rejected(self):
        self.prepare()
        with self.publish_transport(different=True):
            with self.assertRaisesRegex(ValueError, "different content"):
                self.flow.publish()
        self.assertFalse(any(c[:2] == ["helm", "push"] for c in self.calls))

    def test_registry_auth_error_does_not_trigger_push(self):
        self.prepare()
        with self.publish_transport(error="unauthorized"):
            with self.assertRaisesRegex(ValueError, "registry access"):
                self.flow.publish()
        self.assertFalse(any(c[:2] == ["helm", "push"] for c in self.calls))

    def test_absent_chart_is_published_and_digest_recorded(self):
        self.prepare()
        with self.publish_transport(error="manifest_unknown: not found"):
            self.flow.publish()
        self.assertEqual(self.flow.state["chartDigest"], "sha256:" + "a" * 64)
        self.assertTrue(any(c[:2] == ["helm", "push"] for c in self.calls))


    def test_versioning_migration_and_central_baseline(self):
        import sys
        sys.path.insert(0, str(ROOT / 'tests/foundation-ci'))
        from test_versioning import CatalogTest, fv
        fixture = CatalogTest()
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        self.config['foundationVersioning'] = {'enabled': True}
        self.config['sourceRepository'] = 'https://git.example.invalid/source'
        legacy = {'sourceCommit': 'a'*40, 'chart': 'threescale-crs', 'registry': self.config['registry'],
                  'version': '1.2.0', 'digest': 'sha256:'+'a'*64}
        ci.save(self.remote / 'envs/preprod/release.yaml', legacy)
        self.commit_remote()
        self.flow.catalog = lambda: (fv, fixture.catalog)
        with patch.object(self.flow, 'pull_verified', return_value=self.source / 'charts/threescale-crs'):
            self.flow.prepare('publish', False)
        self.flow.state['chartDigest'] = 'sha256:'+'b'*64
        with self.assertRaisesRegex(ValueError, 'Record Foundation'):
            self.flow.update()
        self.assertTrue((self.remote / 'envs/preprod/release.yaml').is_file())
        self.flow.record_chart()
        baseline_key = fv.configuration_key(self.config, self.flow.state['baselineCommit'])
        self.assertIsNotNone(fixture.catalog.read(baseline_key))
        self.flow.update()
        self.assertFalse((self.remote / 'envs/preprod/release.yaml').exists())
        gitops_commit = self.flow.state['gitopsCommit']
        with patch.object(fixture.catalog, 'write', side_effect=ValueError('write unavailable')):
            with self.assertRaisesRegex(ValueError, 'write unavailable'):
                self.flow.record_configuration()
        self.assertEqual(self.git(self.remote, 'rev-parse', 'HEAD'), gitops_commit)
        self.flow.record_configuration()
        self.flow.record_configuration()  # Metadata task retries are idempotent.
        key = fv.configuration_key(self.config, self.flow.state['gitopsCommit'])
        record = fixture.catalog.read(key)
        self.assertEqual(record['artifact']['digest'], 'sha256:'+'b'*64)
        shutil.rmtree(self.flow.gitops)
        shutil.rmtree(self.flow.out)
        shutil.rmtree(self.work / 'threescale-baseline')
        with patch.object(self.flow, 'pull_verified', return_value=self.source / 'charts/threescale-crs') as pull:
            self.flow.prepare('validate', False)
            self.assertEqual(pull.call_args.args[:2], ('1.2.1', 'sha256:'+'b'*64))
        # A chart-only change still gets a distinct GitOps commit for its central snapshot.
        old_head = self.flow.state['baselineCommit']
        self.flow.state.update(mode='publish', chartVersion='1.2.2', chartDigest='sha256:'+'c'*64, manageArgo=False)
        self.flow.record_chart()
        self.flow.update()
        self.assertNotEqual(self.flow.state['gitopsCommit'], old_head)
        self.assertEqual(self.git(self.remote, 'diff', '--name-only', old_head, 'HEAD'), '')
        self.flow.record_configuration()
        # An unrecorded manual GitOps commit must not fall back to the old vendored chart.
        (self.remote / 'unrelated.txt').write_text('manual edit')
        self.commit_remote()
        shutil.rmtree(self.flow.gitops)
        shutil.rmtree(self.flow.out)
        shutil.rmtree(self.work / 'threescale-baseline')
        with self.assertRaisesRegex(ValueError, 'Missing versioning record'):
            self.flow.prepare('publish', False)

    def test_validation_never_writes_foundation_catalog(self):
        self.flow.state = {'mode': 'validate'}
        self.config['foundationVersioning'] = {'enabled': True}
        with patch.object(self.flow, 'catalog', side_effect=AssertionError('unexpected write')):
            self.flow.record_chart()
            self.flow.record_configuration()


class BasicAuthTest(unittest.TestCase):
    def test_header_is_repository_scoped_and_preserves_runtime_configuration(self):
        url = 'https://git.example.invalid/project/_git/3scale-gitops'
        original = {'GIT_CONFIG_COUNT': '1', 'GIT_CONFIG_KEY_0': 'credential.useHttpPath',
                    'GIT_CONFIG_VALUE_0': 'true'}
        result = ci.basic_git_env(url, {'username': 'fixture-user', 'password': 'fixture-pat'}, original)
        self.assertEqual(original['GIT_CONFIG_COUNT'], '1')
        self.assertEqual(result['GIT_CONFIG_COUNT'], '3')
        self.assertEqual(result['GIT_CONFIG_VALUE_0'], 'true')
        self.assertEqual(result['GIT_CONFIG_VALUE_1'], '')
        self.assertEqual(result['GIT_CONFIG_KEY_2'], 'http.' + url + '.extraHeader')
        value = result['GIT_CONFIG_VALUE_2'].removeprefix('Authorization: Basic ')
        self.assertEqual(ci.base64.b64decode(value).decode(), 'fixture-user:fixture-pat')

    def test_bad_urls_and_missing_credentials_fail_closed(self):
        fields = {'username': 'fixture-user', 'password': 'fixture-pat'}
        for url in ('http://git.example.invalid/repo', 'https://user:pass@git.example.invalid/repo',
                    'https://git.example.invalid/repo?token=bad', 'https://git.example.invalid/repo\n'):
            with self.subTest(url=url), self.assertRaises(ValueError):
                ci.basic_git_env(url, fields, {})
        with self.assertRaises(ValueError):
            ci.basic_git_env('https://git.example.invalid/repo', {'username': 'fixture-user'}, {})

    def test_transport_uses_existing_credentials_without_token_in_arguments(self):
        with tempfile.TemporaryDirectory() as directory:
            flow = ci.Flow({'gitopsRepository': 'https://git.example.invalid/repo'}, directory)
            credential = subprocess.CompletedProcess([], 0, 'username=fixture-user\npassword=fixture-pat\n', '')
            for operation in ('clone', 'fetch', 'push'):
                with patch.dict(os.environ, {'GIT_HTTP_AUTH': 'basic'}), \
                        patch.object(ci.subprocess, 'run', return_value=credential), \
                        patch.object(ci, 'run', return_value='') as transport:
                    flow.git(operation, 'origin')
                args, kwargs = transport.call_args
                self.assertNotIn('fixture-pat', str(args))
                self.assertTrue(any(value.startswith('Authorization: Basic ')
                                    for key, value in kwargs['env'].items() if key.startswith('GIT_CONFIG_VALUE_')))


class EnvironmentTest(unittest.TestCase):
    def config(self):
        return {'sourceRepository':'https://git.invalid/source', 'sourceRevision':'dev',
                'gitopsRepository':'https://git.invalid/gitops', 'registry':'oci://registry.invalid/charts',
                'environments': {name:{'sourceRevision':branch, 'branch':target, 'valuesDirectory':'envs/'+name}
                    for name,branch,target in [('dev','dev','dev'),('test','Test','test'),('preprod','release-source','ocp-preprod')]}}

    def test_each_environment_resolves_its_own_source_and_gitops_target(self):
        config = self.config()
        for environment, expected in config['environments'].items():
            actual = ci.environment_config(config, environment)
            self.assertEqual(actual['sourceRevision'], expected['sourceRevision'])
            self.assertEqual(actual['branch'], expected['branch'])
            self.assertEqual(actual['valuesDirectory'], expected['valuesDirectory'])
        self.assertNotEqual(ci.mapping_hash(ci.environment_config(config,'dev')),
                            ci.mapping_hash(ci.environment_config(config,'test')))

    def test_wrong_branch_unknown_environment_and_unsafe_directory_fail(self):
        with self.assertRaisesRegex(ValueError, 'configured environment branch'):
            ci.environment_config(self.config(), 'test', 'dev')
        with self.assertRaisesRegex(ValueError, 'PROD uses approved release promotion'):
            ci.environment_config(self.config(), 'prod')
        config = self.config()
        config['environments']['prod'] = dict(config['environments']['preprod'])
        with self.assertRaisesRegex(ValueError, 'PROD uses approved release promotion'):
            ci.environment_config(config, 'prod')
        config['environments']['test']['valuesDirectory'] = '../preprod'
        with self.assertRaisesRegex(ValueError, 'values directory'):
            ci.environment_config(config, 'test')

    def test_resolver_reports_target_and_pins_mapping_for_later_tasks(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / 'config.yaml'
            ci.save(config, self.config())
            with patch.object(ci.sys, 'argv', ['flow','resolve','--config',str(config),'--workspace',str(root),
                                              '--results-directory',str(root/'results')]), \
                 patch.dict(os.environ, {'TARGET_ENVIRONMENT':'test','SOURCE_REVISION':''}):
                ci.main()
            self.assertEqual((root/'results/source-revision').read_text(), 'Test')
            identity = (root/'results/mapping-hash').read_text()
            with patch.object(ci.sys, 'argv', ['flow','publish','--config',str(config),'--workspace',str(root)]), \
                 patch.dict(os.environ, {'TARGET_ENVIRONMENT':'preprod','SOURCE_REVISION':'','TARGET_MAPPING_HASH':identity}), \
                 self.assertRaisesRegex(ValueError, 'mapping changed after resolution'):
                ci.main()

    def test_persisted_run_cannot_switch_environment_mapping(self):
        with tempfile.TemporaryDirectory() as directory:
            config = ci.environment_config(self.config(), 'test')
            flow = ci.Flow(config, directory)
            flow.record()
            with self.assertRaisesRegex(ValueError, 'mapping changed during the run'):
                ci.Flow({**config, 'branch':'ocp-preprod'}, directory)


class LauncherTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rendered = subprocess.run(['helm', 'template', 'release-pipeline', 'pipelines/chart',
                                   '-n', 'devops', '-f', 'config/application-build/values.yaml', '--set', 'releaseLifecycle.triggers.credentials.create=false'], cwd=ROOT,
                                  text=True, capture_output=True, check=True)
        documents = list(ci.yaml.safe_load_all(rendered.stdout))
        cls.pipeline = next(d for d in documents if d and d['kind'] == 'Pipeline'
                            and d['metadata']['name'] == 'application-3scale-run')
        cls.step = cls.pipeline['spec']['tasks'][0]['taskSpec']['steps'][0]

    def launch(self, overrides=None, fail=False):
        self.requests = []
        with tempfile.TemporaryDirectory() as directory:
            result_path = Path(directory) / 'result'
            env = {e['name']: e['value'] for e in self.step['env']}
            env.update(TARGET_ENVIRONMENT='preprod', SOURCE_REVISION='dev', SOURCE_COMMIT='',
                       RUN_RESULT=str(result_path), SOURCE_RELEASE_VERSION='', RELEASE_VERSION='', EXECUTION_ID='', RUN_NAME='manual-prod-abc12')
            env.update(overrides or {})
            real_run = subprocess.run
            def command(args, **kwargs):
                if args[0] == 'git':
                    return real_run(args, **kwargs)
                if args[0] == 'bash':
                    self.promotion_command = args[2]
                    if fail:
                        raise subprocess.CalledProcessError(1,args)
                    return subprocess.CompletedProcess(args, 0, '', '')
                self.assertEqual(args, ['oc', '-n', 'devops', 'create', '-f', '-',
                                        '-o', 'jsonpath={.metadata.name}'])
                self.requests.append(json.loads(kwargs['input']))
                self.assertEqual(self.requests[-1]['spec']['pipelineRef']['name'],'application-3scale-ci')
                prefix = 'threescale-ci-'
                return subprocess.CompletedProcess(args, 1 if fail else 0, prefix + 'abc12', '')
            with patch.dict(os.environ, env), patch.object(subprocess, 'run', side_effect=command):
                exec(compile(self.step['script'], '<rendered-launcher>', 'exec'), {})
            self.assertIn(result_path.read_text(), ('threescale-ci-abc12','manual-prod-abc12'))

    def test_launcher_runs_full_flow_without_manual_commit(self):
        self.launch()
        run = self.requests[0]
        self.assertNotIn('workspaces', self.pipeline['spec'])
        self.assertNotIn('source-commit', [p['name'] for p in self.pipeline['spec']['params']])
        self.assertNotIn('mode', [p['name'] for p in self.pipeline['spec']['params']])
        self.assertEqual(run['metadata'], {'generateName': 'threescale-ci-', 'namespace': 'devops'})
        spec = run['spec']
        self.assertEqual(spec['taskRunTemplate']['serviceAccountName'], 'pipeline')
        self.assertEqual(spec['timeouts']['pipeline'], '1h0m0s')
        params = {p['name']: p['value'] for p in spec['params']}
        self.assertEqual(params, {'environment': 'preprod', 'source-revision': 'dev', 'source-commit': '',
                                 'mode': 'publish', 'first-deployment': 'false', 'sync-argocd': 'false'})
        workspaces = {w['name']: w for w in spec['workspaces']}
        self.assertEqual(workspaces['source']['volumeClaimTemplate']['spec']['resources']['requests']['storage'], '3Gi')
        for name in ('git-credentials', 'registry-auth'):
            self.assertEqual(workspaces[name]['secret']['secretName'], name)

    def test_launcher_rejects_bad_inputs_before_creating_runs(self):
        for invalid in ({'TARGET_ENVIRONMENT': 'prod'}, {'RELEASE_VERSION':'1.0.0-2026-12-16'}, {'SOURCE_REVISION': 'other-valid-branch'}, {'SOURCE_REVISION': '--help'},
                        {'SOURCE_REVISION': 'dev; echo injected'}):
            with self.subTest(invalid=invalid), self.assertRaises(SystemExit):
                self.launch(invalid)
            self.assertEqual(self.requests, [])

    def test_launcher_prod_promotes_directly_without_child_or_build_pvc(self):
        self.launch({'TARGET_ENVIRONMENT':'prod','SOURCE_REVISION':''})
        self.assertEqual(self.requests,[])
        self.assertIn('python3 /configuration/release_promotion.py',self.promotion_command)
        self.assertNotIn('workspaces',self.pipeline['spec'])
        for invalid in ({'SOURCE_REVISION':'dev'},{'PROD_ENABLED':'false'}):
            with self.subTest(invalid=invalid), self.assertRaises(SystemExit):
                self.launch({'TARGET_ENVIRONMENT':'prod','SOURCE_REVISION':'',**invalid})
            self.assertEqual(self.requests,[])

    def test_launcher_passes_approved_prod_context_and_propagates_failure(self):
        self.launch({'TARGET_ENVIRONMENT':'prod','SOURCE_REVISION':'',
                     'SOURCE_RELEASE_VERSION':'1.0.0-rc.7','RELEASE_VERSION':'1.0.0-2026-12-16','EXECUTION_ID':'owner'})
        self.assertEqual(self.requests,[])
        with self.assertRaises(subprocess.CalledProcessError):
            self.launch({'TARGET_ENVIRONMENT':'prod','SOURCE_REVISION':''},fail=True)

    def test_launcher_source_branch_can_be_left_empty(self):
        self.launch({'SOURCE_REVISION':''})
        params = {p['name']:p['value'] for p in self.requests[0]['spec']['params']}
        self.assertEqual(params['source-revision'], 'dev')

    def test_launcher_always_resolves_branch_without_commit_input(self):
        self.launch({'RUN_MODE': 'publish', 'SOURCE_COMMIT': 'b' * 40})
        params = {p['name']: p['value'] for p in self.requests[0]['spec']['params']}
        self.assertEqual(params['mode'], 'publish')
        self.assertEqual(params['source-commit'], '')
        self.assertEqual(params['sync-argocd'], 'false')

    def test_launcher_always_runs_the_complete_flow(self):
        self.launch({'RUN_MODE': 'validate'})
        params = {p['name']: p['value'] for p in self.requests[0]['spec']['params']}
        self.assertEqual(params['mode'], 'publish')

    def test_launcher_reports_api_failure(self):
        with self.assertRaisesRegex(SystemExit, 'Could not create'):
            self.launch(fail=True)


if __name__ == "__main__":
    unittest.main()
