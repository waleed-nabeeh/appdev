"""Coordinate existing trial pipelines, then propose one pinned release manifest."""
import copy
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time

import release_prepare as rp
from foundation_versioning import Catalog, fingerprint, require


def validate_selection(config, inputs):
    require(inputs.get('release', {}).get('initialBaseline') is True and inputs['release'].get('type', 'normal') in ('normal','hotfix'),
            'Release selection requires an initial baseline and normal or hotfix type')
    require(type(inputs['release'].get('databaseDependency', False)) is bool, 'databaseDependency must be a boolean')
    selected = {'backend': [], 'frontend': [], 'foundation': []}
    for change in rp.selection(inputs):
        require(isinstance(change, dict), 'Invalid release component entry')
        scope = 'foundation' if change.get('type') == 'application-foundation' else change.get('scope')
        require(scope in selected and change.get('type') in ('application', 'application-foundation'), 'Unknown release scope/type')
        require(scope != 'foundation' or change.get('type') == 'application-foundation', 'Foundation entries require application-foundation type')
        name = change.get('component')
        if scope != 'foundation':
            require(config['applicationVersioning'].get('enabled') and config['applications'][scope].get('enabled'),
                    'Selected application scope requires its existing single-run build and versioning enabled')
        allowed = ['3scale'] if scope == 'foundation' else config['applications'][scope]['services']
        require(name in allowed and name not in selected[scope], 'Unknown, disabled or duplicate release component')
        selected[scope].append(name)
    require(any(selected.values()), 'No release components selected')
    return selected


class Cluster:
    def __init__(self, namespace):
        self.namespace = namespace

    def get(self, kind, name):
        result = subprocess.run(['oc', '-n', self.namespace, 'get', kind, name, '-o', 'json', '--ignore-not-found'],
                                capture_output=True, text=True, timeout=45)
        require(result.returncode == 0, 'Cannot read coordinator state or child run; check pipeline RBAC/API')
        return json.loads(result.stdout) if result.stdout.strip() else None

    def create(self, resource):
        result = subprocess.run(['oc', '-n', self.namespace, 'create', '-f', '-', '-o', 'json'],
                                input=json.dumps(resource), capture_output=True, text=True, timeout=45)
        if result.returncode == 0:
            return json.loads(result.stdout)
        existing = self.get(resource['kind'], resource['metadata']['name'])
        require(existing is not None, 'Cannot create coordinator checkpoint or child PipelineRun; inspect quota/RBAC')
        return existing


def results(run):
    return {r['name']: r['value'] for r in run.get('status', {}).get('results', [])}


def outcome(run):
    return next((c.get('status') for c in run.get('status', {}).get('conditions', []) if c.get('type') == 'Succeeded'), 'Unknown')


def checkpoint(config, base_version, run_id, run_name, cluster, seed_path=Path('/configuration/release-inputs.yaml')):
    require(re.fullmatch(r'[0-9a-f-]{36}', run_id), 'Invalid coordinator PipelineRun UID')
    require(re.fullmatch(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)', base_version), 'Supply agreed product base-version X.Y.Z')
    require(config['revision'] == 'ocp', 'Combined trial reads release inputs only from ocp')
    key = 'release-candidate-' + run_id
    identity = fingerprint({'config': config, 'baseVersion': base_version})
    existing = cluster.get('configmap', key)
    if existing:
        saved = json.loads(existing['data']['checkpoint.json'])
        require(saved['identity'] == identity and existing.get('immutable') is True and
                any(owner.get('uid') == run_id and owner.get('name') == run_name for owner in existing.get('metadata', {}).get('ownerReferences', [])),
                'Existing coordinator checkpoint differs')
        return saved
    release = rp.transport(config['repository'], config['revision'])
    with tempfile.TemporaryDirectory(prefix='candidate-inputs-') as directory:
        repo = release.checkout(Path(directory))
        path = rp.safe_path(repo, config['inputsFile'])
        inputs = rp.stage_test_inputs(path, seed_path) if config.get('seedTestInputs', False) else rp.read_yaml(path, label='ocp release-inputs.yaml')
        selected = validate_selection(config, inputs)
        require(inputs['release'].get('type','normal') == 'normal', 'Hotfix must use approval-first release preparation')
        saved = {'identity': identity, 'inputsCommit': release.git(repo, 'rev-parse', 'HEAD').stdout.strip(),
                 'inputsHash': fingerprint(inputs), 'selected': selected, 'sources': {}}
        if config.get('seedTestInputs', False):
            saved['seedTestInputs'] = True
    for scope, names in selected.items():
        if not names:
            continue
        settings = config['threeScale'] if scope == 'foundation' else config['applications'][scope]
        url = settings['sourceRepository']
        branch = settings['sourceRevision']
        source = rp.transport(url, branch)
        with tempfile.TemporaryDirectory(prefix='candidate-source-') as directory:
            head = source.git(Path(directory), 'ls-remote', '--exit-code', source.url, 'refs/heads/' + branch).stdout.split()
        require(len(head) == 2 and re.fullmatch(r'[0-9a-f]{40}', head[0]), 'Cannot capture selected source branch')
        saved['sources'][scope] = {'commit': head[0], 'repository': url, 'branch': branch}
    resource = {'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': {'name': key, 'namespace': cluster.namespace,
                'labels': {'app.kubernetes.io/part-of': 'release-candidate'},
                'ownerReferences': [{'apiVersion': 'tekton.dev/v1', 'kind': 'PipelineRun', 'name': run_name, 'uid': run_id}]},
                'immutable': True, 'data': {'checkpoint.json': json.dumps(saved, sort_keys=True)}}
    actual = cluster.create(resource)
    require(actual.get('immutable') is True and actual['data'] == resource['data'], 'Competing coordinator checkpoint differs')
    return saved


def child_spec(config, saved, scope, run_id, namespace):
    source = saved['sources'][scope]
    names = saved['selected'][scope]
    if scope == 'foundation':
        pipeline = 'application-3scale-ci'
        params = {'environment': config['environment'], 'source-revision': source['branch'], 'source-commit': source['commit'],
                  'mode': 'publish', 'sync-argocd': 'false', 'first-deployment': 'false'}
        if saved.get('approvedFoundation'):
            params['approved-foundation'] = json.dumps(saved['approvedFoundation'], sort_keys=True)
        workspaces = [{'name': 'source', 'volumeClaimTemplate': {'spec': {'accessModes': ['ReadWriteOnce'],
                      'resources': {'requests': {'storage': config['foundationWorkspaceSize']}}}}},
                      {'name': 'git-credentials', 'secret': {'secretName': 'git-credentials'}},
                      {'name': 'registry-auth', 'secret': {'secretName': 'registry-auth'}}]
    else:
        pipeline = 'application-' + scope + '-build'
        params = {'services': ','.join(names), 'source-url': source['repository'], 'source-revision': source['branch'],
                  'source-commit': source['commit'], 'selection-mode': 'manual', 'env': config['applications'][scope]['env']}
        workspaces = []
    spec = {'pipelineRef': {'name': pipeline}, 'params': [{'name': k, 'value': v} for k, v in params.items()],
            'taskRunTemplate': {'serviceAccountName': config['serviceAccount']}, 'timeouts': {'pipeline': '4h0m0s'}}
    if workspaces:
        spec['workspaces'] = workspaces
    return {'apiVersion': 'tekton.dev/v1', 'kind': 'PipelineRun', 'metadata': {
        'name': 'release-' + scope + '-' + run_id.replace('-', '')[:20], 'namespace': namespace,
        'labels': {'customer.mofa.gov.sa/release-run': run_id},
        'annotations': {'customer.mofa.gov.sa/release-inputs': saved['inputsHash']}}, 'spec': spec}


def verify_child(actual, expected):
    require(actual['metadata'].get('labels', {}).get('customer.mofa.gov.sa/release-run') ==
            expected['metadata']['labels']['customer.mofa.gov.sa/release-run'] and
            actual['metadata'].get('annotations', {}).get('customer.mofa.gov.sa/release-inputs') ==
            expected['metadata']['annotations']['customer.mofa.gov.sa/release-inputs'] and
            actual['spec'].get('pipelineRef') == expected['spec']['pipelineRef'] and
            actual['spec'].get('params') == expected['spec']['params'] and
            actual['spec'].get('taskRunTemplate', {}).get('serviceAccountName') == expected['spec']['taskRunTemplate']['serviceAccountName'],
            'Existing child PipelineRun differs from pinned release selections')


def verify_fanout(cluster, launcher, fanout, source_commit):
    require(fanout is not None, 'Launcher actual build run is missing')
    metadata = fanout['metadata']
    annotations = metadata.get('annotations', {})
    dispatcher_name = annotations.get('customer.mofa.gov.sa/dispatcher', '')
    require(re.fullmatch(r'[a-z0-9][a-z0-9.-]{0,252}', dispatcher_name), 'Actual build omitted its dispatcher TaskRun name')
    task = cluster.get('taskrun', dispatcher_name)
    require(task is not None, 'Dispatcher TaskRun is missing; retain it until release coordination finishes')
    owners = task['metadata'].get('ownerReferences', [])
    require(outcome(task) == 'True' and metadata.get('labels', {}).get('customer.mofa.gov.sa/dispatch-uid') == task['metadata'].get('uid') and
            task['metadata'].get('labels', {}).get('tekton.dev/pipelineTask') == 'dispatch' and
            any(o.get('kind') == 'PipelineRun' and o.get('uid') == launcher['metadata']['uid'] and
                o.get('name') == launcher['metadata']['name'] for o in owners) and
            results(task).get('pipeline-run') == metadata['name'] and
            results(task).get('commit') == source_commit and
            annotations.get('customer.mofa.gov.sa/source-commit') == source_commit,
            'Actual build or dispatcher TaskRun does not belong to this pinned launcher')


def build_all(config, saved, run_id, cluster, sleep=time.sleep, clock=time.monotonic, reuse_only=False):
    expected = {scope: child_spec(config, saved, scope, run_id, cluster.namespace)
                for scope, names in saved['selected'].items() if names}
    for scope, child in expected.items():
        actual = cluster.get('pipelinerun', child['metadata']['name']) if reuse_only else cluster.create(child)
        require(actual is not None, 'Original child run is missing; recovery will not start a replacement build')
        verify_child(actual, child)
        print('Started/reused ' + scope + ': ' + child['metadata']['name'], flush=True)
    deadline = clock() + config.get('waitSeconds', 15000)
    completed = {}
    while len(completed) < len(expected):
        require(clock() < deadline, 'Timed out waiting for selected pipelines; inspect child runs before restarting')
        for scope, child in expected.items():
            if scope in completed:
                continue
            run = cluster.get('pipelinerun', child['metadata']['name'])
            require(run is not None, 'A selected child PipelineRun disappeared')
            verify_child(run, child)
            require(outcome(run) != 'False', 'Selected ' + scope + ' run failed: ' + child['metadata']['name'] + '; release orchestration stopped')
            if outcome(run) != 'True':
                continue
            if scope == 'foundation':
                values = results(run)
                require(values.get('source-commit') == saved['sources'][scope]['commit'], 'Foundation source result differs from captured source')
                approved = saved.get('approvedFoundation')
                if approved and approved.get('buildAfterApproval') is True:
                    require(values.get('chart-version') == approved['chartVersion'] and
                            re.fullmatch(r'sha256:[0-9a-f]{64}', values.get('chart-digest','')) and
                            re.fullmatch(r'[0-9a-f]{40}', values.get('gitops-commit','')),
                            '3scale child results differ from the approved source build plan')
                elif approved:
                    require((values.get('chart-version'), values.get('chart-digest'), values.get('gitops-commit')) ==
                            (approved['chartVersion'], approved['chartDigest'], approved['configuration']['commit']),
                            '3scale child results differ from the approved chart/configuration')
                completed[scope] = {'runName': run['metadata']['name'], 'runId': run['metadata']['uid'],
                    **{key: values[name] for key, name in (('sourceCommit', 'source-commit'), ('gitopsCommit', 'gitops-commit'),
                      ('chartVersion', 'chart-version'), ('chartDigest', 'chart-digest'))}}
            else:
                child_name = results(run).get('build-pipeline-run')
                require(isinstance(child_name, str) and re.fullmatch(r'[a-z0-9-]+', child_name), 'Launcher omitted its actual build run')
                fanout = cluster.get('pipelinerun', child_name)
                verify_fanout(cluster, run, fanout, saved['sources'][scope]['commit'])
                require(outcome(fanout) != 'False', 'Actual ' + scope + ' build failed: ' + child_name + '; release orchestration stopped')
                if outcome(fanout) == 'True':
                    completed[scope] = {'runName': child_name, 'runId': fanout['metadata']['uid']}
            if scope in completed:
                print(scope + ' actual run passed: ' + completed[scope]['runName'], flush=True)
        if len(completed) < len(expected):
            sleep(10)
    print('All selected actual pipelines passed; collecting one combined manifest', flush=True)
    return {'inputsCommit': saved['inputsCommit'], 'inputsHash': saved['inputsHash'],
            'selected': saved['selected'], 'sources': saved['sources'], 'runs': completed,
            **({'seedTestInputs': True} if saved.get('seedTestInputs') else {})}


def collect_combined(config, inputs, input_commit, input_hash, scripts, captured):
    selected = validate_selection(config, inputs)
    require(selected == captured['selected'] and set(captured['runs']) == {k for k, v in selected.items() if v}, 'Completed runs do not match release selection')
    if selected['foundation']:
        initial = {'release': inputs['release'], 'changes': [{'type': 'application-foundation', 'component': '3scale'}]}
        manifest = rp.collect(config, initial, input_commit, input_hash, scripts, captured['runs']['foundation'])
    else:
        manifest = {'schemaVersion': 1, 'release': {'type': 'normal', 'initialBaseline': True,
                    'databaseDependency': inputs['release'].get('databaseDependency', False) or bool(scripts), 'databaseScripts': scripts},
                    'inputs': {'repository': config['repository'], 'branch': config['revision'], 'commit': input_commit,
                               'path': config['inputsFile'], 'sha256': input_hash}, 'evidence': {}, 'changes': []}
    store = Catalog(config['foundationVersioning'])
    with tempfile.TemporaryDirectory(prefix='candidate-evidence-') as directory:
        repo = store.checkout(Path(directory))
        manifest['evidence']['applicationVersioningCommit'] = store.git(repo, 'rev-parse', 'HEAD').stdout.strip()
        manifest['evidence']['versioningRepository'] = config['foundationVersioning']['repository']
        for scope in ('backend', 'frontend'):
            if not selected[scope]:
                continue
            run = captured['runs'][scope]
            require(re.fullmatch(r'[0-9a-f-]{36}', run['runId']) and re.fullmatch(r'[a-z0-9-]+', run['runName']), 'Invalid completed application run identity')
            settings = config['applications'][scope]
            path = config['applicationVersioning']['directory'] + '/runs/' + config['applicationVersioning']['environment'] + '/' + scope + '-' + run['runId'] + '.yaml'
            record = rp.read_yaml(rp.safe_path(repo, path), label='Completed ' + scope + ' versioning record')
            source = captured['sources'][scope]
            require(record.get('status') == 'gitops-updated' and record.get('runId') == run['runId'] and record.get('runName') == run['runName'] and
                    record.get('scope') == scope and record.get('environment') == config['applicationVersioning']['environment'] and
                    record.get('sourceCommit') == source['commit'] and record.get('sourceUrl') == source['repository'] and
                    record.get('sourceRevision') == source['branch'] and record.get('buildEnvironment') == settings['env'] and
                    set(record.get('selected', [])) == set(selected[scope]) and re.fullmatch(r'[0-9a-f]{40}', record.get('gitopsCommit', '')),
                    'Application completion record differs from the selected successful run')
            require(set(record.get('images', {})) == set(selected[scope]), 'Application artifact count differs from selection')
            for service in selected[scope]:
                image = record['images'][service]
                require(image['repository'] == settings['imageRepository'] + '/' + service and
                        re.fullmatch(r'sha256:[0-9a-f]{64}', image.get('digest', '')) and
                        image.get('tag') == record['versions'][service]['version'] and
                        image.get('image') == image['repository'] + '@' + image['digest'], 'Application image differs from its version reservation')
                manifest['changes'].append({'type': 'application', 'scope': scope, 'component': service,
                    'imageTag': image['tag'], 'imageDigest': image['digest'], 'imageRepository': image['repository'],
                    'source': copy.deepcopy(source), 'build': {**run, 'versioningRecord': path},
                    'configuration': {**settings['gitops'], 'commit': record['gitopsCommit']}})
    return manifest


def main():
    config = rp.read_yaml(Path('/configuration/config.yaml'), projected_root=Path('/configuration'))
    require(os.environ.get('MANUAL_RELEASE', 'false') in ('true', 'false'), 'manual-release must be true or false')
    manual = os.environ.get('MANUAL_RELEASE', 'false') == 'true'
    if manual:
        config = {**config, 'seedTestInputs': False}
    cluster = Cluster(os.environ['RUN_NAMESPACE'])
    run_id, run_name = os.environ['RUN_ID'], os.environ['RUN_NAME']
    base_version = os.environ.get('BASE_VERSION', '')
    resume = os.environ.get('RESUME_RUN', '')
    if resume:
        require(re.fullmatch(r'release-candidate-[0-9a-f-]{36}', resume), 'Enter the original failed release-candidate worker name')
        original = cluster.get('pipelinerun', resume)
        require(original is not None and original['spec'].get('pipelineRef', {}).get('name') == 'application-release-candidate-workflow' and
                outcome(original) == 'False' and original['spec'].get('taskRunTemplate', {}).get('serviceAccountName') == config['serviceAccount'],
                'Resume requires the original failed coordinator worker with the configured service account')
        params = {p['name']: p['value'] for p in original['spec'].get('params', [])}
        require(not params.get('resume-run'), 'Resume the original coordinator, not another recovery run')
        base_version = params.get('base-version', '')
        manual = params.get('manual-release', 'false') == 'true'
        if manual:
            config = {**config, 'seedTestInputs': False}
        run_id, run_name = original['metadata']['uid'], original['metadata']['name']
        require(cluster.get('configmap', 'release-candidate-' + run_id) is not None,
                'Original retry checkpoint is missing; cannot safely reuse completed work')
        print('Resuming completed work from: ' + run_name, flush=True)
    saved = checkpoint(config, base_version, run_id, run_name, cluster)
    captured = build_all(config, saved, run_id, cluster, reuse_only=bool(resume))
    result = rp.prepare(config, base_version, run_id, captured=captured, direct=manual)
    for name, value in result.items():
        (Path('/tekton/results') / name).write_text(value)


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print('Release candidate failed: ' + (str(error) if isinstance(error, ValueError) else
              'inspect selected child runs, repository access, API connectivity and CA trust'), flush=True)
        raise SystemExit(1)
