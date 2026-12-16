#!/usr/bin/env python3
"""Build 3scale configuration with its source-owned checks and publish a pinned OCI chart."""
import argparse
import copy
import base64
import json
import hashlib
import importlib.util
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

import yaml


def require(ok, message):
    if not ok:
        raise ValueError(message)


def run(args, *, cwd=None, capture=False, include_stderr=False, env=None):
    result = subprocess.run([str(a) for a in args], cwd=cwd, text=True,
                            stdout=subprocess.PIPE if capture else None,
                            stderr=subprocess.PIPE if capture else None, env=env)
    # Classify errors without echoing raw Git/registry output, URLs or credentials.
    if result.returncode:
        operation = str(args[1])
        if args[0] == "git":
            index = 1
            while index < len(args) and args[index] == "-c":
                index += 2
            operation = str(args[index]) if index < len(args) else "command"
        error = ((result.stderr or "") + (result.stdout or "")).lower()
        reasons = [
            (("dubious ownership", "unsafe repository"), "checkout ownership is not trusted by Git"),
            (("ssl certificate", "certificate verify", "unable to get local issuer"), "TLS certificate trust failed"),
            (("authentication failed", "401", "could not read username", "terminal prompts disabled"), "Git/registry authentication failed"),
            (("403", "access denied"), "access was denied; check repository/registry permissions"),
            (("remote branch", "couldn't find remote ref"), "requested remote branch/ref was not found"),
            (("could not resolve", "name or service not known"), "DNS resolution failed"),
            (("failed to connect", "connection refused", "connection timed out"), "network connection failed"),
            (("permission denied", "operation not permitted"), "filesystem or account permission denied"),
            (("not a git repository",), "expected Git checkout is missing or unreadable"),
        ]
        detail = next((message for patterns, message in reasons if any(p in error for p in patterns)),
                      "unclassified error; inspect repository access and workspace permissions")
        raise ValueError(f"{args[0]} {operation} failed (exit {result.returncode}): {detail}")
    return (result.stdout + (result.stderr if include_stderr else "")).strip() if capture else ""


def load(path):
    with open(path) as handle:
        return yaml.safe_load(handle)


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False, width=4096))


def relative(root, value):
    require(bool(value) and not Path(value).is_absolute(), "Expected a repository-relative path")
    path = (root / value).resolve()
    require(path != root.resolve() and root.resolve() in path.parents, "Path escapes repository")
    return path


def basic_git_env(url, fields, environment):
    parsed = urlsplit(url)
    require(parsed.scheme == 'https' and parsed.hostname and not parsed.username and not parsed.password
            and not parsed.query and not parsed.fragment and not any(c in url for c in '\r\n'),
            'Explicit Git authentication requires a credential-free HTTPS repository URL')
    require(fields.get('username') and fields.get('password'), 'Git credential lookup did not return both fields')
    env = dict(environment)
    count = env.get('GIT_CONFIG_COUNT', '') or '0'
    require(count.isdigit() and int(count) < 100, 'Invalid Git runtime configuration count')
    count = int(count)
    token = base64.b64encode((fields['username'] + ':' + fields['password']).encode()).decode()
    # Reset headers only for this exact repository, preserving all other config.
    for index, value in enumerate(('', 'Authorization: Basic ' + token), count):
        env[f'GIT_CONFIG_KEY_{index}'] = f'http.{url}.extraHeader'
        env[f'GIT_CONFIG_VALUE_{index}'] = value
    env['GIT_CONFIG_COUNT'] = str(count + 2)
    return env


def environment_config(config, environment, requested_revision=''):
    require(environment not in ('prod', 'dr') and environment in config.get('environments', {}), 'Environment is not configured for 3scale CI; PROD uses approved release promotion')
    target = config['environments'][environment]
    revision = target.get('sourceRevision', config.get('sourceRevision', ''))
    require(isinstance(revision, str) and revision and not revision.startswith('-') and revision != 'HEAD' and '@{' not in revision,
            'Configure a source branch for this environment')
    require(not requested_revision or requested_revision == revision,
            'Source revision differs from the configured environment branch')
    for branch in (revision, target.get('branch', '')):
        require(isinstance(branch, str) and branch, 'Configure both source and GitOps branches for this environment')
        result = subprocess.run(['git', 'check-ref-format', '--branch', branch], capture_output=True)
        require(result.returncode == 0, 'Environment contains an invalid source or GitOps branch')
    directory = target.get('valuesDirectory', '')
    require(isinstance(directory, str) and directory and not Path(directory).is_absolute() and
            '..' not in Path(directory).parts, 'Invalid environment values directory')
    selected = {**{k:v for k,v in config.items() if k not in ('environments', 'promotionTargets')},
                **target, 'sourceRevision': revision, 'environment': environment}
    require(selected['registry'].startswith('oci://'), 'registry must start with oci://')
    return selected


def mapping_hash(config):
    return hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()


def sources(config, version):
    return [
        {"repoURL": config["registry"].removeprefix("oci://"),
         "chart": "threescale-crs", "targetRevision": version,
         "helm": {"releaseName": config["releaseName"], "valueFiles": [
             f"$values/{config['valuesDirectory']}/values.yaml",
             f"$values/{config['valuesDirectory']}/openapi.yaml"]}},
        {"repoURL": config["gitopsRepository"], "targetRevision": config["branch"], "ref": "values"},
    ]


def application_for_chart(app, c, version):
    app = copy.deepcopy(app)
    require(app.get("kind") == "Application" and app.get("apiVersion") == "argoproj.io/v1alpha1",
            "applicationFile must contain exactly one Argo CD Application")
    require(app["metadata"]["name"] == c["applicationName"] and
            app["metadata"]["namespace"] == c["argocdNamespace"], "Argo Application identity mismatch")
    spec = app["spec"]
    require(spec.get("project") and spec.get("destination"), "Incomplete existing Argo Application")
    existing = spec.get("sources") or [spec.get("source", {})]
    require(any(s.get("repoURL") == c["gitopsRepository"] and
                s.get("targetRevision") == c["branch"] for s in existing),
            "Application does not track the selected GitOps repository/branch")
    legacy = len(existing) == 1 and existing[0].get('repoURL') == c['gitopsRepository'] and existing[0].get('path') == 'charts/threescale-crs'
    oci = (len(existing) == 2 and
           existing[0].get('repoURL') == c['registry'].removeprefix('oci://') and
           existing[0].get('chart') == 'threescale-crs' and
           not existing[0].get('path') and
           existing[1] == {'repoURL': c['gitopsRepository'], 'targetRevision': c['branch'], 'ref': 'values'})
    require(legacy or oci, 'Application source layout differs from the expected 3scale chart and values repository')
    old_helm = next((s.get("helm", {}) for s in existing if s.get("path") or s.get("chart")), {})
    require(not (set(old_helm) - {"releaseName", "valueFiles"}),
            "Application has Helm overrides; review them before the OCI transition")
    require(old_helm.get("releaseName", c["releaseName"]) == c["releaseName"],
            "Configured Helm release name differs from existing Application")
    expected_values = (sources(c, version)[0]['helm']['valueFiles'] if oci else
                       [f'../../{c["valuesDirectory"]}/values.yaml', f'../../{c["valuesDirectory"]}/openapi.yaml'])
    require(old_helm.get('valueFiles', []) == expected_values,
            'Application values files differ from the validated environment inputs; review before migration')
    require(not spec.get("syncPolicy", {}).get("automated") or
            spec["syncPolicy"]["automated"].get("enabled") is False,
            "Disable automatic synchronization before the approved chart update")
    require(spec.get("syncPolicy", {}).get("automated") != {},
            "Disable automatic synchronization before the approved chart update")
    spec.pop("source", None)
    spec["sources"] = sources(c, version)
    # Preserve project, destination, policy, annotations and all unrelated settings.
    return app


class Flow:
    def __init__(self, config, workspace):
        self.config = config
        self.work = Path(workspace).resolve()
        self.source = self.work / "source"
        self.gitops = self.work / "threescale-gitops"
        self.out = self.work / "threescale-output"
        self.state_file = self.work / "threescale-state.json"
        self.state = json.loads(self.state_file.read_text()) if self.state_file.exists() else {}
        identity = mapping_hash(config)
        require(not self.state.get('mappingHash') or self.state['mappingHash'] == identity,
                '3scale environment mapping changed during the run; start a fresh run')
        self.state['mappingHash'] = identity

    def check_source_repository(self):
        origin = self.git('config', '--get', 'remote.origin.url', cwd=self.source)
        require(origin.strip() == self.config['sourceRepository'],
                '3scale source checkout repository differs from the resolved mapping')

    def git_command(self, *args):
        opts = ["-c", "core.hooksPath=/dev/null",
                "-c", "safe.directory=", "-c", f"safe.directory={self.source}",
                "-c", f"safe.directory={self.gitops}"]
        return ["git", *opts, *args]

    def git(self, *args, cwd=None):
        env = None
        if os.environ.get('GIT_HTTP_AUTH') == 'basic' and args[0] in ('clone', 'fetch', 'push'):
            url = self.config['gitopsRepository']
            try:
                credential = subprocess.run(self.git_command('credential', 'fill'), cwd=self.work,
                                            input='url=' + url + '\n\n', text=True, capture_output=True,
                                            timeout=25)
            except subprocess.TimeoutExpired:
                raise ValueError('Git credential lookup timed out before explicit Basic authentication') from None
            require(credential.returncode == 0, 'Git credential lookup failed before explicit Basic authentication')
            fields = dict(line.split('=', 1) for line in credential.stdout.splitlines() if '=' in line)
            env = basic_git_env(url, fields, os.environ)
        return run(self.git_command(*args), cwd=cwd or self.gitops, capture=True, env=env)

    def debug_git_access(self):
        # Never print raw config, helper output, URLs, headers or Git stderr.
        print('--- 3scale Git diagnostics v1 (read-only remote probes) ---', flush=True)
        print(f'Git runtime UID={os.getuid()} GID={os.getgid()}', flush=True)
        home = Path(os.environ.get('HOME', '/nonexistent'))
        for name in ('.gitconfig', '.git-credentials'):
            path = home / name
            try:
                info = path.stat()
                print(f'HOME/{name}: present=true nonempty={info.st_size > 0} readable={os.access(path, os.R_OK)} mode={info.st_mode & 0o777:o}', flush=True)
            except OSError:
                print(f'HOME/{name}: unavailable', flush=True)
        env = {**os.environ, 'GIT_TERMINAL_PROMPT': '0', 'GIT_ASKPASS': '/bin/false',
               'GIT_TRACE': '0', 'GIT_TRACE_PACKET': '0', 'GIT_TRACE_CURL': '0',
               'GIT_CURL_VERBOSE': '0', 'GIT_TRACE2': '0', 'GIT_TRACE2_EVENT': '0',
               'GIT_TRACE2_PERF': '0'}

        def execute(*args, input=None, trace=False, basic_fields=None):
            selected_env = dict(env)
            if basic_fields is not None:
                selected_env = basic_git_env(args[-2], basic_fields, selected_env)
            if trace:
                selected_env.update(GIT_TRACE_CURL='1', GIT_TRACE_CURL_NO_DATA='1', GIT_TRACE_REDACT='1')
            # A rejected HTTP credential can make Git erase a store entry. Probe
            # a fresh private HOME copy each time so the actual clone is unaffected.
            with tempfile.TemporaryDirectory(prefix='threescale-git-debug-') as directory:
                isolated_home = Path(directory) / 'home'
                shutil.copytree(home, isolated_home)
                selected_env['HOME'] = str(isolated_home)
                return subprocess.run(self.git_command(*args), cwd=self.work, input=input,
                                      text=True, capture_output=True, env=selected_env, timeout=25)

        try:
            helpers = execute('config', '--get-all', 'credential.helper')
            values = helpers.stdout.splitlines()
            print(f'Credential helpers: count={len(values)} store-enabled={"store" in values}', flush=True)
            headers = execute('config', '--get-regexp', r'^http\..*extraheader$|^http\.extraheader$')
            print(f'HTTP extraHeader configured={headers.returncode == 0}', flush=True)
        except (OSError, subprocess.TimeoutExpired):
            print('Git configuration probe unavailable', flush=True)

        for label, url, ref in (
                ('source', self.config.get('sourceRepository', ''), 'HEAD'),
                ('gitops', self.config['gitopsRepository'], 'refs/heads/' + self.config['branch'])):
            parsed = urlsplit(url)
            if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
                print(f'{label}: probe skipped; URL absent or unsuitable for safe diagnostics', flush=True)
                continue
            try:
                setting = execute('config', '--get-urlmatch', 'credential.useHttpPath', url)
                value = setting.stdout.strip().lower()
                print(f'{label}: credential.useHttpPath={value if value in ("true", "false") else "unset-or-other"}', flush=True)
                credential = execute('credential', 'fill', input='url=' + url + '\n\n')
                fields = dict(line.split('=', 1) for line in credential.stdout.splitlines() if '=' in line)
                print(f'{label}: credential-fill exit={credential.returncode} username-present={bool(fields.get("username"))} password-present={bool(fields.get("password"))}', flush=True)
                probe = execute('ls-remote', '--exit-code', '--', url, ref, trace=True)
                codes = re.findall(r'Recv header: HTTP/\S+\s+(\d{3})\b', probe.stderr, re.I)
                methods = sorted(set(m.lower() for m in re.findall(
                    r'Recv header: www-authenticate:\s*(Basic|Bearer|Negotiate|NTLM|Digest)\b', probe.stderr, re.I)))
                outcome = 'readable' if probe.returncode == 0 else 'ref-missing' if probe.returncode == 2 else 'failed'
                print(f'{label}: remote={outcome} exit={probe.returncode} HTTP-statuses={",".join(codes) or "unavailable"} auth-challenges={",".join(methods) or "unavailable"}', flush=True)
                if fields.get('username') and fields.get('password'):
                    basic = execute('ls-remote', '--exit-code', '--', url, ref, trace=True, basic_fields=fields)
                    statuses = re.findall(r'Recv header: HTTP/\S+\s+(\d{3})\b', basic.stderr, re.I)
                    result = 'readable' if basic.returncode == 0 else 'ref-missing' if basic.returncode == 2 else 'failed'
                    print(f'{label}: explicit-basic remote={result} exit={basic.returncode} HTTP-statuses={",".join(statuses) or "unavailable"}', flush=True)
            except subprocess.TimeoutExpired:
                print(f'{label}: diagnostic probe timed out (25s limit per command)', flush=True)
            except OSError:
                print(f'{label}: diagnostic command unavailable', flush=True)
        print('--- End 3scale Git diagnostics ---', flush=True)

    def catalog(self):
        spec = importlib.util.spec_from_file_location('foundation_versioning', Path(__file__).with_name('foundation_versioning.py'))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module, module.Catalog(self.config['foundationVersioning'])

    def catalog_enabled(self):
        return self.config.get('foundationVersioning', {}).get('enabled', False)

    def artifact(self, module, version, digest, commit):
        return module.artifact(self.config['registry'], 'threescale-crs', version, digest,
                               self.config['sourceRepository'], commit)

    def configuration_record(self, module, artifact, directory, source_commit=None):
        return {'schemaVersion': 1, 'status': 'gitops-updated', 'artifact': {k: artifact[k] for k in ('chart', 'registry', 'version', 'digest')},
                'files': module.files(directory), 'sourceRepository': self.config['sourceRepository'],
                'sourceCommit': source_commit or self.state['sourceCommit'],
                'target': {k: self.config[k] for k in ('gitopsRepository', 'branch', 'valuesDirectory')}}

    def record_chart(self):
        if self.state['mode'] == 'validate' or not self.catalog_enabled():
            return
        module, catalog = self.catalog()
        records = {}
        legacy = self.state.get('legacyBaseline')
        if legacy:
            old_artifact = self.artifact(module, legacy['version'], legacy['digest'], legacy['sourceCommit'])
            records[module.chart_key(old_artifact)] = old_artifact
            records[module.configuration_key(self.config, self.state['baselineCommit'])] = self.configuration_record(
                module, old_artifact, relative(self.gitops, self.config['valuesDirectory']), legacy['sourceCommit'])
        if records:
            catalog.write(records)
        artifact = self.artifact(module, self.state['chartVersion'], self.state['chartDigest'], self.state['sourceCommit'])
        marker = str(Path(module.configuration_key(self.config, self.state['baselineCommit'])).parent / 'catalog.yaml')
        records = {module.chart_key(artifact): artifact}
        existing_marker = catalog.read(marker)
        records[marker] = existing_marker or {'schemaVersion': 1, 'bootstrapCommit': self.state['baselineCommit'],
                          'target': {k: self.config[k] for k in ('gitopsRepository', 'branch', 'valuesDirectory')}}
        self.state['versioningPublicationCommit'] = catalog.write(records)
        self.record()
        print('Foundation publication recorded; GitOps update may proceed')

    def record_configuration(self):
        if self.state['mode'] == 'validate' or not self.catalog_enabled():
            return
        module, catalog = self.catalog()
        artifact = self.artifact(module, self.state['chartVersion'], self.state['chartDigest'], self.state['sourceCommit'])
        key = module.configuration_key(self.config, self.state['gitopsCommit'])
        record = self.configuration_record(module, artifact, relative(self.gitops, self.config['valuesDirectory']))
        self.state['versioningConfigurationCommit'] = catalog.write({key: record})
        self.record()
        print('GitOps configuration recorded in versioning repository; deployment health is not asserted')

    def record(self):
        self.state_file.write_text(json.dumps(self.state, indent=2))

    def check_approved_configuration(self, directory, baseline=False):
        expected = self.state.get('approvedFoundation')
        if not expected or (expected.get('buildAfterApproval') is True and not baseline):
            return
        actual = {name: hashlib.sha256((directory / name).read_bytes()).hexdigest()
                  if (directory / name).is_file() else None
                  for name in ('values.yaml', 'openapi.yaml', 'vault-inventory.yaml')}
        require(actual == expected['configuration']['files'],
                'Generated 3scale configuration differs from the approved release; prepare a new release')

    def prepare(self, mode, first_deployment):
        c = self.config
        require(mode in ("validate", "publish"), "mode must be validate or publish")
        require(os.environ.get('SYNC_ARGOCD') != 'true' or c.get('argocd', {}).get('enabled', False),
                'Argo integration is disabled in Helm configuration')
        require(re.fullmatch(r"[a-z][a-z0-9-]*", c["environment"]), "Invalid environment")
        url = urlsplit(c["gitopsRepository"])
        require(url.scheme == "https" and url.hostname and not url.username and not url.password,
                "GitOps URL must be HTTPS without embedded credentials")
        require(re.fullmatch(r"oci://[a-zA-Z0-9][a-zA-Z0-9.:-]*(/[a-zA-Z0-9._-]+)+", c["registry"]),
                "OCI registry must contain a host/namespace without credentials, query or tag")
        self.git("check-ref-format", "--branch", c["branch"], cwd=self.source)
        require(not self.gitops.exists(), "Use a fresh workspace for each run")
        print(f"Reading GitOps baseline from branch {c['branch']}", flush=True)
        print('Git authentication setup: build-compatible HOME/store; repository-scoped explicit Basic for transport when enabled', flush=True)
        if os.environ.get('GIT_ACCESS_DEBUG') == 'true':
            self.debug_git_access()
        self.git("clone", "--depth", "1", "--branch", c["branch"], "--",
                 c["gitopsRepository"], self.gitops, cwd=self.work)
        self.state = {"mode": mode, "baselineCommit": self.git("rev-parse", "HEAD"),
                      "sourceCommit": self.git("rev-parse", "HEAD", cwd=self.source)}
        chart = self.source / "charts/threescale-crs"
        info = load(chart / "Chart.yaml")
        version = str(info["version"])
        require(info["name"] == "threescale-crs", "Unexpected chart name")
        require(re.fullmatch(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(-[0-9A-Za-z.-]+)?", version),
                "Chart.yaml must contain an approved SemVer without build metadata")
        self.state["chartVersion"] = version
        approved = os.environ.get('APPROVED_FOUNDATION', '')
        if approved:
            require(len(approved) <= 65536, 'Approved Foundation input is too large')
            expected = json.loads(approved)
            require(isinstance(expected, dict) and expected.get('type') == 'application-foundation' and
                    expected.get('component') == '3scale' and expected.get('chart') == 'threescale-crs' and
                    expected.get('registry') == c['registry'] and expected.get('chartVersion') == version,
                    '3scale chart identity/version differs from the approved release')
            source = expected.get('source', {})
            require(source.get('repository') == c['sourceRepository'] and
                    source.get('commit') == self.state['sourceCommit'] and
                    re.fullmatch(r'[0-9a-f]{40}', source.get('commit', '')),
                    '3scale checkout differs from the approved source commit')
            target = expected.get('configuration', {})
            require((target.get('repository'), target.get('branch'), target.get('directory'), target.get('commit')) ==
                    (c['gitopsRepository'], c['branch'], c['valuesDirectory'], self.state['baselineCommit']),
                    '3scale GitOps baseline differs from the approved release')
            require(isinstance(target.get('files'), dict) and
                    ((expected.get('buildAfterApproval') is True and 'chartDigest' not in expected and 'chartSource' not in expected) or
                     re.fullmatch(r'sha256:[0-9a-f]{64}', expected.get('chartDigest', ''))),
                    'Approved 3scale configuration hashes or chart digest are missing')
            self.state['approvedFoundation'] = expected
            self.check_approved_configuration(relative(self.gitops, c['valuesDirectory']), baseline=True)
        self.out.mkdir()
        old = relative(self.gitops, c["valuesDirectory"])
        baseline = self.work / "threescale-baseline"
        build = ["python3", "values/tools/build.py", c["environment"], "--out", self.out]
        if (old / "values.yaml").exists():
            require((old / "openapi.yaml").is_file(), "Baseline openapi.yaml is missing")
            baseline.mkdir()
            shutil.copy2(old / "values.yaml", baseline / "values.yaml")
            metadata = old / "release.yaml"
            central = None
            if self.catalog_enabled():
                module, catalog = self.catalog()
                central = catalog.read(module.configuration_key(c, self.state['baselineCommit']))
                marker = str(Path(module.configuration_key(c, self.state['baselineCommit'])).parent / 'catalog.yaml')
                managed = catalog.read(marker)
                require(central is not None or managed is None or managed.get('bootstrapCommit') == self.state['baselineCommit'],
                        'Missing versioning record for GitOps HEAD; retry previous record-configuration task or repair baseline')
                if central:
                    require(central['files'] == module.files(old), 'GitOps files differ from recorded baseline')
                    require(central['target'] == {k: c[k] for k in ('gitopsRepository', 'branch', 'valuesDirectory')},
                            'Recorded configuration target differs')
            if central:
                if metadata.exists():
                    self.state['legacyBaseline'] = load(metadata)
                release = central['artifact']
                self.state['baselineArtifact'] = release
                self.state['baselineSourceCommit'] = central.get('sourceCommit')
                require(release['chart'] == 'threescale-crs' and release['registry'] == c['registry'],
                        'Recorded baseline chart differs from configuration')
                baseline_chart = self.pull_verified(release['version'], release['digest'], 'baseline-chart')
            elif metadata.exists():
                release = load(metadata)
                self.state["legacyBaseline"] = release
                self.state["baselineArtifact"] = release
                self.state["baselineSourceCommit"] = release.get("sourceCommit")
                require(release["chart"] == "threescale-crs" and release["registry"] == c["registry"],
                        "Baseline chart registry/name differs from configured registry")
                baseline_chart = self.pull_verified(release["version"], release["digest"], "baseline-chart")
            else:
                require(not self.catalog_enabled() or (self.gitops / 'charts/threescale-crs/Chart.yaml').is_file(),
                        'No versioning record for this GitOps commit; retry the previous record-configuration task or repair the baseline')
                baseline_chart = self.gitops / "charts/threescale-crs"
                require((baseline_chart / "Chart.yaml").is_file(), "No legacy chart or OCI release baseline")
            rendered = run(["helm", "template", c["releaseName"], baseline_chart,
                            "-f", old / "values.yaml", "-f", old / "openapi.yaml"], capture=True)
            (baseline / "rendered.yaml").write_text(rendered + "\n")
            build += ["--baseline", baseline]
        else:
            require(first_deployment, "Environment values missing; explicitly authorize first-deployment")
            require(not old.exists() or not any(old.iterdir()), "Incomplete environment baseline; repair it first")
        # These source scripts validate copies/temporary files; never install tools at pipeline runtime.
        run(["python3", "values/tests/run_tests.py"], cwd=self.source)
        run(["bash", "charts/threescale-crs/tests/run.sh"], cwd=self.source)
        run(build, cwd=self.source)
        self.check_approved_configuration(self.out)
        # Validate the existing Git-managed Application before any registry or Git write.
        manage_argo = c.get('argocd', {}).get('enabled', False)
        self.state['manageArgo'] = manage_argo
        app_path = c.get("applicationFile", "") if manage_argo else ''
        if mode == "publish" and manage_argo:
            require(app_path, "Configure the existing Argo Application file in the GitOps branch before publishing")
        if app_path:
            app = load(relative(self.gitops, app_path))
            self.state["application"] = application_for_chart(app, c, version)
        self.record()
        print(f"Validated {c['environment']}; source {self.state['sourceCommit']}; chart {version}")

    def pull_verified(self, version, digest, directory):
        require(re.fullmatch(r"sha256:[0-9a-f]{64}", str(digest)), "Invalid OCI digest")
        require(re.fullmatch(r"[0-9A-Za-z.-]+", str(version)), "Invalid OCI version")
        folder = self.work / directory
        folder.mkdir(exist_ok=True)
        log = run(["helm", "pull", f"{self.config['registry']}/threescale-crs",
                   "--version", version, "--destination", folder], capture=True, include_stderr=True)
        require(f"Digest: {digest}" in log, "OCI chart digest differs from recorded baseline")
        archive = folder / f"threescale-crs-{version}.tgz"
        import tarfile
        with tarfile.open(archive) as package:
            for member in package.getmembers():
                require(not member.issym() and not member.islnk() and not member.isdev(), "Unsafe chart archive entry")
                relative(folder, member.name)
            package.extractall(folder)
        return folder / "threescale-crs"

    def publish(self):
        if self.state["mode"] == "validate":
            print("Validation only: no chart or Git writes")
            return
        version = self.state["chartVersion"]
        dest = self.work / "threescale-package"
        dest.mkdir()
        run(["helm", "package", self.source / "charts/threescale-crs", "--destination", dest])
        archive = dest / f"threescale-crs-{version}.tgz"
        # A same-version artifact is reusable only if the packaged file is identical.
        existing = self.work / "existing-chart"
        existing.mkdir()
        pull = subprocess.run(["helm", "pull", f"{self.config['registry']}/threescale-crs",
                               "--version", version, "--destination", str(existing)], capture_output=True, text=True)
        if pull.returncode == 0:
            import tarfile
            def content(path):
                with tarfile.open(path) as package:
                    return {m.name: (m.type, package.extractfile(m).read() if m.isfile() else m.linkname)
                            for m in package.getmembers()}
            require(content(archive) == content(existing / archive.name),
                    "Chart version already exists with different content; increment Chart.yaml version")
            log = pull.stdout + pull.stderr
        else:
            require(not self.state.get('approvedFoundation') or self.state['approvedFoundation'].get('buildAfterApproval') is True,
                    'Approved 3scale chart is unavailable; release execution cannot publish a replacement')
            # Fail closed on TLS/auth/network errors, not as if the chart did not exist.
            error = (pull.stdout + pull.stderr).lower()
            require("not found" in error or "manifest_unknown" in error or "404" in error,
                    "Cannot establish whether OCI chart version exists; check registry access")
            log = run(["helm", "push", archive, self.config["registry"]], capture=True, include_stderr=True)
        match = re.search(r"Digest:\s*(sha256:[0-9a-f]{64})", log)
        require(match, "Registry did not return an OCI digest")
        if self.state.get('approvedFoundation') and self.state['approvedFoundation'].get('buildAfterApproval') is not True:
            require(match.group(1) == self.state['approvedFoundation']['chartDigest'],
                    'OCI chart digest differs from the approved release')
        self.state["chartDigest"] = match.group(1)
        self.record()
        print(f"Chart published/reused: threescale-crs:{version} {match.group(1)}")

    def update(self):
        if self.state["mode"] == "validate":
            return
        c = self.config
        self.git("fetch", "--depth", "1", "origin", c["branch"])
        require(self.git("rev-parse", "FETCH_HEAD") == self.state["baselineCommit"],
                "GitOps branch changed during validation; rerun against the new baseline")
        target = relative(self.gitops, c["valuesDirectory"])
        target.mkdir(parents=True, exist_ok=True)
        for name in ("values.yaml", "openapi.yaml", "vault-inventory.yaml"):
            shutil.copy2(self.out / name, target / name)
        changed = [str(target / name) for name in ('values.yaml', 'openapi.yaml', 'vault-inventory.yaml')]
        if self.catalog_enabled():
            require(self.state.get('versioningPublicationCommit'), 'Record Foundation publication before updating GitOps')
            if (target / 'release.yaml').exists():
                require(self.state.get('legacyBaseline'), 'Legacy baseline was not imported')
                (target / 'release.yaml').unlink()
                changed.append(str(target / 'release.yaml'))
        else:
            save(target / "release.yaml", {"sourceCommit": self.state["sourceCommit"], "chart": "threescale-crs",
                 "registry": c["registry"], "version": self.state["chartVersion"], "digest": self.state["chartDigest"]})
            changed.append(str(target / 'release.yaml'))
        if self.state.get('manageArgo', False):
            app_path = relative(self.gitops, c["applicationFile"])
            save(app_path, self.state["application"])
            changed.append(str(app_path))
        self.git("add", "--", *changed)
        previous = self.state.get('baselineArtifact', {})
        chart_changed = self.catalog_enabled() and (previous.get('version'), previous.get('digest')) != (
            self.state['chartVersion'], self.state['chartDigest'])
        provenance_changed = self.catalog_enabled() and self.state.get('baselineSourceCommit') != self.state['sourceCommit']
        changed_paths = self.git("diff", "--cached", "--name-only")
        if self.state.get('approvedFoundation') and self.state['approvedFoundation'].get('buildAfterApproval') is not True:
            require(not changed_paths and not chart_changed and not provenance_changed,
                    '3scale replay would alter the approved GitOps configuration; prepare a new release')
        if changed_paths or chart_changed or provenance_changed:
            self.git("-c", "user.name=MOFA Pipeline", "-c", "user.email=pipelines@mofa.gov.sa", "commit",
                     "--allow-empty", "-m", f"3scale({c['environment']}): {self.state['sourceCommit']} chart {self.state['chartVersion']}")
            # No force/rebase: a competing publication must re-run deletion gates.
            self.git("push", "origin", f"HEAD:refs/heads/{c['branch']}")
        self.state["gitopsCommit"] = self.git("rev-parse", "HEAD")
        self.record()
        print(f"GitOps updated: {c['branch']} {self.state['gitopsCommit']}")

    def sync(self, enabled):
        if not enabled:
            print("Argo sync disabled; no Application API calls performed")
            return
        require(self.config.get('argocd', {}).get('enabled', False), 'Argo integration is disabled in Helm configuration')
        require(self.state["mode"] == "publish", "sync requires publish mode")
        c = self.config
        command = ["oc", "-n", c["argocdNamespace"]]
        def get():
            return json.loads(run([*command, "get", "application.argoproj.io", c["applicationName"], "-o", "json"], capture=True))
        app = get()
        expected = self.state["application"]["spec"]
        require(app["spec"] == expected,
                "Live Application differs from Git. Reconcile its managing root/Application first, then rerun")
        require(not app.get("operation") and app.get("status", {}).get("operationState", {}).get("phase") != "Running",
                "Argo Application already has a running operation")
        revisions = [self.state["chartVersion"], self.state["gitopsCommit"]]
        patch = [{"op": "test", "path": "/metadata/resourceVersion", "value": app["metadata"]["resourceVersion"]},
                 {"op": "add", "path": "/operation", "value": {"initiatedBy": {"username": "mofa-3scale-pipeline"},
                  "sync": {"prune": False, "revisions": revisions, "sources": expected["sources"]}}}]
        run([*command, "patch", "application.argoproj.io", c["applicationName"], "--type=json", "-p", json.dumps(patch)], capture=True)
        deadline = time.monotonic() + int(c.get("healthTimeoutSeconds", 900))
        while time.monotonic() < deadline:
            app = get()
            require(app["spec"] == expected, "Argo Application configuration changed during sync")
            status = app.get("status", {})
            operation = status.get("operationState", {})
            ours = operation.get("operation", {}).get("sync", {}).get("revisions") == revisions
            if ours:
                require(operation.get("phase") not in ("Failed", "Error"), "Argo synchronization failed; inspect Application status")
                if (operation.get("phase") == "Succeeded" and status.get("sync", {}).get("status") == "Synced"
                        and status.get("sync", {}).get("revisions") == revisions
                        and status.get("health", {}).get("status") == "Healthy"):
                    print("3scale Argo Application is Synced and Healthy at the published revisions")
                    return
            time.sleep(5)
        raise ValueError("Timed out waiting for the published revisions to become Synced and Healthy")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=["resolve", "prepare", "publish", "record_chart", "update", "record_configuration", "sync"])
    parser.add_argument("--config", required=True)
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--results-directory", default="/tekton/results")
    args = parser.parse_args()
    config = load(args.config)
    env = os.environ.get("TARGET_ENVIRONMENT", "preprod")
    selected = environment_config(config, env, os.environ.get('SOURCE_REVISION', ''))
    identity = mapping_hash(selected)
    if args.stage == 'resolve':
        output = Path(args.results_directory)
        output.mkdir(parents=True, exist_ok=True)
        for name, value in {'source-revision': selected['sourceRevision'], 'mapping-hash': identity}.items():
            (output / name).write_text(value)
        print('3scale environment: ' + env, flush=True)
        print('Source: ' + selected['sourceRepository'] + ' / ' + selected['sourceRevision'], flush=True)
        print('GitOps: ' + selected['gitopsRepository'] + ' / ' + selected['branch'] + ' / ' + selected['valuesDirectory'], flush=True)
        return
    require(not os.environ.get('TARGET_MAPPING_HASH') or os.environ['TARGET_MAPPING_HASH'] == identity,
            '3scale environment mapping changed after resolution; start a fresh run')
    flow = Flow(selected, args.workspace)
    if args.stage == 'prepare':
        flow.check_source_repository()
    if args.stage == "prepare":
        flow.prepare(os.environ.get("RUN_MODE", "publish"), os.environ.get("FIRST_DEPLOYMENT", "false") == "true")
    elif args.stage == "sync":
        flow.sync(os.environ.get("SYNC_ARGOCD", "false") == "true")
    else:
        getattr(flow, args.stage)()


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, subprocess.TimeoutExpired, yaml.YAMLError) as error:
        print(f"3scale pipeline failed: {error}", file=sys.stderr)
        sys.exit(1)
