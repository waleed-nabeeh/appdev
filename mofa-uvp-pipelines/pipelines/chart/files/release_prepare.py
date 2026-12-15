"""Prepare an initial Foundation release proposal; never approve or deploy it."""
import json
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import tempfile
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler

import yaml
from foundation_versioning import Catalog, artifact, chart_key, configuration_key, files, fingerprint, require


class ReleaseCatalog(Catalog):
    root_directory = 'releases'
    commit_message = 'Reserve product release candidate'

    def request(self, run_id):
        return self.read('requests/' + run_id + '.yaml')

    def reserve(self, run_id, base_version, manifest):
        if manifest.get('release', {}).get('workflow') == 'promotion':
            version = manifest['release']['id']
            require(re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+-[0-9]{4}-[0-9]{2}-[0-9]{2}', version), 'Invalid production release version')
            record = {'runId': run_id, 'requestHash': fingerprint(manifest), 'manifest': manifest}
            self.write({'requests/' + run_id + '.yaml': record, 'promotions/' + version + '.yaml': record})
            return record
        for _ in range(10):
            with tempfile.TemporaryDirectory(prefix='release-reserve-') as directory:
                repo = self.checkout(Path(directory))
                request_path = self.path(repo, 'requests/' + run_id + '.yaml')
                if request_path.exists():
                    old = yaml.safe_load(request_path.read_text())
                    require(old['requestHash'] == fingerprint(manifest), 'Run reservation belongs to different release inputs')
                    return old
                parent = self.path(repo, 'candidates/' + base_version)
                numbers = [int(p.stem) for p in parent.glob('*.yaml') if p.stem.isdigit()]
                # Preserve the product high-water mark copied from master; service versions
                # are independent and must not seed this counter.
                for snapshot in (repo / 'environments/preprod/product/preprod.yaml',):
                    if snapshot.is_file() and not snapshot.is_symlink():
                        product = read_yaml(snapshot)
                        match = re.fullmatch(re.escape(base_version) + r'-rc\.([0-9]+)', str(product.get('version', '')))
                        if match:
                            numbers.append(int(match.group(1)))
                candidate = base_version + '-rc.' + str(max(numbers, default=0) + 1)
                record = {'runId': run_id, 'requestHash': fingerprint(manifest), 'manifest': {**manifest,
                          'release': {**manifest['release'], 'id': candidate}}}
                try:
                    self.write({'requests/' + run_id + '.yaml': record,
                                'candidates/' + base_version + '/' + candidate.rsplit('.', 1)[1] + '.yaml': record})
                    return record
                except ValueError as error:
                    if 'conflicts with an existing immutable' not in str(error):
                        raise
        raise ValueError('Release candidate reservations remained busy; retry preparation')


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Azure:
    def __init__(self, transport, api_version='6.0'):
        url = urlsplit(transport.url)
        match = re.fullmatch(r'(.+)/_git/([^/]+)', url.path)
        require(match is not None and api_version == '6.0', 'Expected an Azure Git URL and supported REST version 6.0')
        self.base = url.scheme + '://' + url.netloc + match[1] + '/_apis/git/repositories/' + quote(match[2], safe='')
        self.headers = {'Accept': 'application/json', 'Content-Type': 'application/json'}
        scoped = 'http.' + transport.url + '.extraHeader'
        index = next(i for i in reversed(range(int(transport.env.get('GIT_CONFIG_COUNT', '0'))))
                     if transport.env.get('GIT_CONFIG_KEY_' + str(i)) == scoped and
                     transport.env.get('GIT_CONFIG_VALUE_' + str(i), '').startswith('Authorization: Basic '))
        self.headers['Authorization'] = transport.env['GIT_CONFIG_VALUE_' + str(index)].split(': ', 1)[1]
        self.api_version = api_version

    def call(self, method, path, body=None, query=None):
        query = {**(query or {}), 'api-version': self.api_version}
        request = Request(self.base + path + '?' + urlencode(query),
                          data=json.dumps(body).encode() if body is not None else None,
                          headers=self.headers, method=method)
        try:
            with build_opener(NoRedirect()).open(request, timeout=30) as response:
                require(response.status in (200, 201), 'Unexpected Azure PR response status')
                data = response.read(2 * 1024 * 1024 + 1)
                require(len(data) <= 2 * 1024 * 1024, 'Azure PR response too large')
                return json.loads(data)
        except HTTPError as error:
            raise ValueError('Azure release PR request failed with HTTP ' + str(error.code)) from None
        except (URLError, TimeoutError, json.JSONDecodeError):
            raise ValueError('Azure release PR request failed; check endpoint, CA trust and API access') from None

    def proposal(self, source, target, version, manifest_path, reviewers):
        query = {'searchCriteria.status': 'active', 'searchCriteria.sourceRefName': source,
                 'searchCriteria.targetRefName': target}
        existing = self.call('GET', '/pullrequests', query=query).get('value', [])
        require(len(existing) <= 1, 'Multiple active release PRs for the same proposal')
        pr = existing[0] if existing else self.call('POST', '/pullrequests', {
            'sourceRefName': source, 'targetRefName': target,
            'title': 'Release ' + version + ' - initial trial',
            'description': 'Review ' + manifest_path + '. Pinned source/configuration revisions and available artifact references are captured. Check the manifest workflow before execution. '
                           'This PR does not deploy, approve itself or bypass branch policies. Database work remains external.',
            'reviewers': [{'id': reviewer} for reviewer in reviewers]})
        require(pr.get('sourceRefName') == source and pr.get('targetRefName') == target
                and pr.get('status') == 'active' and not pr.get('forkSource'), 'Unexpected release PR identity/status')
        require(isinstance(pr.get('pullRequestId'), int) and pr['pullRequestId'] > 0, 'Azure did not return a PR ID')
        return pr['pullRequestId']


def read_yaml(path, *, projected_root=None, label='Release input/record'):
    if projected_root is not None:
        # Kubelet projects ConfigMap keys through ..data symlinks. Only this trusted
        # mount may follow them, and the final target must remain inside the mount.
        root = projected_root.resolve(strict=True)
        resolved = path.resolve(strict=True)
        require(resolved.is_relative_to(root), 'Mounted release configuration escapes its volume')
        path = resolved
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 1024 * 1024,
            label + ' is missing, unsafe or exceeds 1 MiB')
    value = yaml.safe_load(path.read_text())
    require(isinstance(value, dict), 'Expected a YAML mapping')
    return value


def safe_path(root, name):
    path = root / name
    require(not Path(name).is_absolute() and '..' not in Path(name).parts and
            path.resolve().is_relative_to(root.resolve()) and
            not any(p.is_symlink() for p in [path, *(root / p for p in path.relative_to(root).parents)]),
            'Release path must stay inside its repository without symlinks')
    return path


def transport(repository, revision):
    return Catalog({'repository': repository, 'revision': revision, 'directory': 'foundation'})


def stage_test_inputs(path, seed_path):
    """Stage the requested test selection in the proposal; never push directly to ocp."""
    seed = read_yaml(seed_path, projected_root=seed_path.parent, label='Mounted test input template')
    previous = read_yaml(path) if path.exists() else {}
    release = {**seed['release'], **previous.get('release', {})}
    require(release.get('initialBaseline') is True and release.get('type') == 'normal',
            'Automatic test inputs require the explicit initial normal trial')
    require(type(release.get('databaseDependency')) is bool, 'databaseDependency must be a boolean')
    prepared = {**previous, 'release': release, 'components': seed['components']}
    prepared.pop('changes', None)  # Replace the obsolete component selector only.
    if prepared != previous:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(prepared, sort_keys=False))
    return prepared


def selection(inputs):
    """Normalize the editable three-section input and retain old changes inputs."""
    if 'components' not in inputs:
        return inputs.get('changes', [])
    require('changes' not in inputs, 'Use components or legacy changes, not both')
    groups = inputs['components']
    require(isinstance(groups, dict) and not set(groups) - {'backend', 'frontend', 'foundation'}, 'Unknown component group')
    changes = []
    for scope in ('backend', 'frontend', 'foundation'):
        group = groups.get(scope, {'enabled': False})
        require(isinstance(group, dict) and type(group.get('enabled')) is bool, 'Each component group requires enabled: true/false')
        if not group['enabled']:
            continue
        names = group.get('services' if scope != 'foundation' else 'components')
        require(isinstance(names, list) and names and all(isinstance(n, str) and re.fullmatch(r'[a-z0-9-]+', n) for n in names)
                and len(set(names)) == len(names), 'Select a nonempty unique component list')
        changes.extend({'type': 'application-foundation' if scope == 'foundation' else 'application',
                        'component': name, **({'scope': scope} if scope != 'foundation' else {})} for name in names)
    require(changes, 'Enable at least one component group')
    return changes


def collect(config, inputs, input_commit, input_hash, database_scripts=None, foundation_run=None):
    release = inputs.get('release', {})
    database_scripts = database_scripts or []
    require(release.get('initialBaseline') is True, 'This increment requires explicit initialBaseline: true; production-delta handling is not enabled')
    require(release.get('type', 'normal') == 'normal', 'Hotfix preparation is not enabled')
    require(type(release.get('databaseDependency', False)) is bool, 'databaseDependency must be a boolean')
    changes = selection(inputs)
    require(isinstance(changes, list) and len(changes) == 1 and
            changes[0].get('type') == 'application-foundation' and changes[0].get('component') == '3scale',
            'Use application-release-candidate for combined BE/FE/Foundation selections')
    c = config['threeScale']
    foundation = Catalog(config['foundationVersioning'])
    with tempfile.TemporaryDirectory(prefix='release-foundation-') as directory:
        repo = foundation.checkout(Path(directory))
        versioning_commit = foundation.git(repo, 'rev-parse', 'HEAD').stdout.strip()
        gitops = transport(c['gitopsRepository'], c['branch'])
        with tempfile.TemporaryDirectory(prefix='release-gitops-') as checkout:
            checkout = gitops.checkout(Path(checkout))
            if foundation_run:
                expected = foundation_run['gitopsCommit']
                require(re.fullmatch(r'[0-9a-f]{40}', expected), 'Invalid completed Foundation GitOps commit')
                gitops.git(checkout, 'fetch', '--depth', '1', 'origin', expected)
                gitops.git(checkout, 'checkout', '--detach', 'FETCH_HEAD')
            gitops_commit = gitops.git(checkout, 'rev-parse', 'HEAD').stdout.strip()
            snapshot = read_yaml(foundation.path(repo, configuration_key(c, gitops_commit)), label='3scale configuration record')
            require(snapshot.get('status') == 'gitops-updated', 'Configuration publication has not completed')
            require(snapshot.get('target') == {k: c[k] for k in ('gitopsRepository', 'branch', 'valuesDirectory')}, 'Recorded GitOps target differs')
            require(snapshot.get('files') == files(safe_path(checkout, c['valuesDirectory'])), 'Generated GitOps files differ from the recorded configuration')
        reference = snapshot['artifact']
        require(reference['chart'] == 'threescale-crs' and reference['registry'] == c['registry'], 'Unexpected 3scale chart identity')
        published = read_yaml(foundation.path(repo, chart_key(reference)), label='Published chart record')
        artifact(reference['registry'], reference['chart'], reference['version'], reference['digest'],
                 published['sourceRepository'], published['sourceCommit'])
        require(all(published[k] == reference[k] for k in ('chart', 'registry', 'version', 'digest')), 'Chart and configuration records differ')
        require(snapshot.get('sourceRepository') == c['sourceRepository'] and
                re.fullmatch(r'[0-9a-f]{40}', snapshot.get('sourceCommit', '')), 'Configuration source provenance is missing; upgrade and rerun 3scale publication first')
        if foundation_run:
            require(snapshot['sourceCommit'] == foundation_run['sourceCommit'] and
                    reference['digest'] == foundation_run['chartDigest'] and reference['version'] == foundation_run['chartVersion'],
                    'Foundation evidence differs from the completed child run')
        else:
            source = transport(c['sourceRepository'], c['sourceRevision'])
            with tempfile.TemporaryDirectory(prefix='release-source-') as directory:
                head = source.git(Path(directory), 'ls-remote', '--exit-code', source.url,
                                  'refs/heads/' + c['sourceRevision']).stdout.split()
                require(len(head) == 2 and head[0] == snapshot['sourceCommit'],
                        'Source branch moved since the recorded configuration; run 3scale publication before release preparation')
        change = {'type': 'application-foundation', 'component': '3scale', 'chartVersion': reference['version'],
                  'chartDigest': reference['digest'], 'chart': reference['chart'], 'registry': reference['registry'],
                  'source': {'repository': c['sourceRepository'], 'branch': c['sourceRevision'], 'commit': snapshot['sourceCommit']},
                  'chartSource': {'repository': published['sourceRepository'], 'commit': published['sourceCommit']},
                  'configuration': {'repository': c['gitopsRepository'], 'branch': c['branch'], 'directory': c['valuesDirectory'],
                                    'commit': gitops_commit, 'files': snapshot['files']}, 'changeType': 'initial'}
    return {'schemaVersion': 1, 'release': {'type': 'normal', 'initialBaseline': True,
            'databaseDependency': release.get('databaseDependency', False) or bool(database_scripts), 'databaseScripts': database_scripts},
            'inputs': {'repository': config['repository'], 'branch': config['revision'], 'commit': input_commit,
                       'path': config['inputsFile'], 'sha256': input_hash},
            'evidence': {'versioningRepository': config['foundationVersioning']['repository'], 'commit': versioning_commit},
            'changes': [change]}


def prepare(config, base_version, run_id, api_factory=Azure, seed_path=Path('/configuration/release-inputs.yaml'), captured=None, planner=None, direct=False):
    require(re.fullmatch(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)', base_version),
            'Enter the agreed product base-version as X.Y.Z; no product version is assumed')
    require(re.fullmatch(r'[a-zA-Z0-9-]{1,100}', run_id), 'Invalid PipelineRun identity')
    require(isinstance(config.get('reviewers', []), list) and all(isinstance(r, str) and re.fullmatch(r'[0-9a-fA-F-]{36}', r) for r in config.get('reviewers', [])), 'Reviewers must be Azure identity IDs')
    require(config['revision'] == 'ocp', 'Release preparation is restricted to the ocp trial branch')
    require(not direct or (captured is not None and not planner and not captured.get('seedTestInputs')),
            'Manual release requires completed builds from committed inputs')
    release_store = ReleaseCatalog({**config['foundationVersioning'], 'directory': 'releases'})
    release_git = transport(config['repository'], config['revision'])
    request_identity = fingerprint({'config': config, 'baseVersion': base_version, **({'captured': captured} if captured else {}), **({'workflow': 'approval-first'} if planner else {}), **({'manualRelease': True} if direct else {})})
    existing = release_store.request(run_id)
    with tempfile.TemporaryDirectory(prefix='release-proposal-') as directory:
        repo = release_git.checkout(Path(directory))
        target_commit = release_git.git(repo, 'rev-parse', 'HEAD').stdout.strip()
        inputs_path = safe_path(repo, config['inputsFile'])
        if captured and captured.get('seedTestInputs'):
            stage_test_inputs(inputs_path, seed_path)
        if direct and existing:
            previous = existing['manifest']
            require(previous['preparation']['requestIdentity'] == request_identity, 'Manual release retry inputs differ')
            name = 'releases/' + previous['release']['id'] + '/release.yaml'
            path = safe_path(repo, name)
            if path.exists():
                require(read_yaml(path) == previous and fingerprint(read_yaml(inputs_path)) == previous['inputs']['sha256'],
                        'Committed release or inputs changed after manual release')
                return {'release-version': previous['release']['id'], 'manifest-path': name,
                        'manifest-commit': release_git.git(repo, 'log', '-1', '--format=%H', '--', name).stdout.strip(),
                        'pull-request-id': '', 'pull-request-url': ''}
        if captured:
            require(target_commit == captured['inputsCommit'], 'Release ocp branch changed during builds; retain the successful child runs and review the input change')
        if existing:
            manifest = existing['manifest']
            require(manifest['preparation']['requestIdentity'] == request_identity, 'Existing run belongs to different preparation settings')
            require(manifest['inputs']['commit'] == target_commit, 'Release target changed during preparation; start a fresh run')
        else:
            if not inputs_path.exists():
                inputs_path.parent.mkdir(parents=True, exist_ok=True)
                inputs_path.write_text(seed_path.read_text())
            inputs = read_yaml(inputs_path)
            scripts = release_git.git(repo, 'ls-files', '--', '*.sql', '*.SQL').stdout.splitlines()
            if planner:
                manifest = planner(config, inputs, target_commit, fingerprint(inputs), scripts)
            elif captured:
                require(fingerprint(inputs) == captured['inputsHash'], 'Release selections changed during builds')
                from release_candidate import collect_combined
                manifest = collect_combined(config, inputs, target_commit, fingerprint(inputs), scripts, captured)
            else:
                manifest = collect(config, inputs, target_commit, fingerprint(inputs), scripts)
            if captured and captured.get('seedTestInputs'):
                manifest['inputs']['origin'] = 'proposal'
                manifest['inputs']['baseCommit'] = target_commit
            if direct:
                manifest['release']['workflow'] = 'manual'
                manifest['release']['status'] = 'gitops-updated'
                manifest['release']['deploymentVerified'] = False
            manifest['preparation'] = {'runId': run_id, 'requestIdentity': request_identity, 'createdAt': datetime.now(timezone.utc).isoformat()}
            manifest = release_store.reserve(run_id, base_version, manifest)['manifest']
        # Recreate a missing seed deterministically on task retry without replacing existing inputs.
        if not inputs_path.exists():
            inputs_path.parent.mkdir(parents=True, exist_ok=True)
            inputs_path.write_text(seed_path.read_text())
        require(fingerprint(read_yaml(inputs_path)) == manifest['inputs']['sha256'], 'Release inputs changed after capture')
        version = manifest['release']['id']
        manifest_name = 'releases/' + version + '/release.yaml'
        manifest_path = safe_path(repo, manifest_name)
        require(not manifest_path.exists(), 'Release manifest already exists in the target branch')
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(yaml.safe_dump(manifest, sort_keys=False))
        branch = config['revision'] if direct else 'release/proposals/' + run_id
        if not direct:
            release_git.git(repo, 'checkout', '-b', branch)
        release_git.git(repo, 'add', '--', str(inputs_path.relative_to(repo)), manifest_name)
        # Fixed author/committer dates make a retry reproduce the identical proposal commit.
        release_git.env.update(GIT_AUTHOR_DATE=manifest['preparation']['createdAt'], GIT_COMMITTER_DATE=manifest['preparation']['createdAt'])
        release_git.git(repo, '-c', 'user.name=MOFA Pipeline', '-c', 'user.email=pipelines@mofa.gov.sa',
                        'commit', '-m', ('Record manual release ' if direct else 'Propose release ') + version)
        release_git.git(repo, 'push', 'origin', 'HEAD:refs/heads/' + branch)
        if direct:
            print('Manual release recorded on ocp; GitOps updated, Argo deployment health not verified', flush=True)
            return {'release-version': version, 'manifest-path': manifest_name,
                    'manifest-commit': release_git.git(repo, 'rev-parse', 'HEAD').stdout.strip(),
                    'pull-request-id': '', 'pull-request-url': ''}
        pr_id = api_factory(release_git, config.get('apiVersion', '6.0')).proposal(
            'refs/heads/' + branch, 'refs/heads/' + config['revision'], version, manifest_name, config.get('reviewers', []))
        result = {'release-version': version, 'manifest-path': manifest_name,
                  'manifest-commit': release_git.git(repo, 'rev-parse', 'HEAD').stdout.strip(),
                  'pull-request-id': str(pr_id), 'pull-request-url': config['repository'] + '/pullrequest/' + str(pr_id)}
        print(yaml.safe_dump(manifest, sort_keys=False))
        print('Release approval PR: ' + result['pull-request-url'])
        return result


def initialize_inputs(config, seed_path=Path('/configuration/release-inputs.yaml')):
    """Create the starting input on ocp; preserve an existing validated selection."""
    from release_candidate import validate_selection
    require(config['revision'] == 'ocp', 'Release inputs may only be initialized on ocp')
    release_git = transport(config['repository'], config['revision'])
    seed = read_yaml(seed_path, projected_root=seed_path.parent, label='Starting release inputs')
    validate_selection(config, seed)
    for attempt in range(3):
        with tempfile.TemporaryDirectory(prefix='release-inputs-') as directory:
            repo = release_git.checkout(Path(directory))
            path = safe_path(repo, config['inputsFile'])
            if path.exists():
                validate_selection(config, read_yaml(path))
                print('Existing release inputs preserved on ocp', flush=True)
                return {'inputs-path': config['inputsFile'],
                        'inputs-commit': release_git.git(repo, 'rev-parse', 'HEAD').stdout.strip()}
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(yaml.safe_dump(seed, sort_keys=False))
            release_git.git(repo, 'add', '--', config['inputsFile'])
            release_git.git(repo, '-c', 'user.name=MOFA Pipeline', '-c', 'user.email=pipelines@mofa.gov.sa',
                            'commit', '-m', 'Initialize manual release inputs')
            pushed = release_git.git(repo, 'push', 'origin', 'HEAD:refs/heads/ocp', allow_failure=True)
            if pushed.returncode == 0:
                print('Starting release inputs committed to ocp; no builds or PR started', flush=True)
                return {'inputs-path': config['inputsFile'],
                        'inputs-commit': release_git.git(repo, 'rev-parse', 'HEAD').stdout.strip()}
            require(any(marker in pushed.stderr.lower() for marker in
                        ('non-fast-forward', 'fetch first', 'remote contains work')),
                    'Release input push failed; check ocp write permission and branch policy')
    raise ValueError('Release branch remained busy; retry preparation')


if __name__ == '__main__':
    try:
        configuration = read_yaml(Path('/configuration/config.yaml'), projected_root=Path('/configuration'), label='Mounted release configuration')
        result = (initialize_inputs(configuration) if os.environ.get('INITIALIZE_INPUTS') == 'true' else
                  prepare(configuration, os.environ.get('BASE_VERSION', ''), os.environ['RUN_ID']))
        for name, value in result.items():
            (Path(os.environ['RESULTS_DIRECTORY']) / name).write_text(value)
    except Exception as error:
        # Never dump transport objects, credentials, URLs from network exceptions or remote file content.
        if isinstance(error, ValueError):
            print('Release preparation failed: ' + str(error))
        else:
            print('Release preparation failed; inspect inputs, repository permissions, network and CA trust')
        raise SystemExit(1)
