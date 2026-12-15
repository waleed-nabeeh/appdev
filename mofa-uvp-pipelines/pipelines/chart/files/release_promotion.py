"""Approved promotion of completed preprod artifacts through existing promotion pipelines."""
import copy
from datetime import datetime, timezone
import re
import time

import release_prepare as rp
import release_candidate as rc
import release_lifecycle as life
from foundation_versioning import fingerprint, require


def source_record(config, version, api_factory=rp.Azure):
    require(re.fullmatch(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)-rc\.[1-9][0-9]*', version),
            'Supply the completed preprod source-release-version X.Y.Z-rc.N')
    source_config = {**config, 'environment': 'preprod'}
    pr_id, on_branch = life.version_approval(source_config, version, api_factory)
    manifest, selected, approval, store = life.approved(source_config, pr_id, api_factory)
    require(fingerprint(on_branch) == fingerprint(manifest), 'Preprod release differs from its merged approval')
    record = store.read('executions/' + version + '/preprod.yaml')
    require(record and record.get('status') == 'gitops-updated' and record.get('environment') == 'preprod' and
            record.get('approval') == approval, 'Preprod release has not completed successfully with this approval')
    require(rc.validate_selection(config, {'release': manifest['release'], 'changes': record.get('changes', [])}) == selected,
            'Preprod execution component set differs from its approval')
    for change in record['changes']:
        if change['type'] == 'application':
            scope, name = change['scope'], change['component']
            require(change.get('imageRepository') == config['applications'][scope]['imageRepository'] + '/' + name and
                    re.fullmatch(r'sha256:[0-9a-f]{64}', change.get('imageDigest', '')) and
                    re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}', change.get('imageTag', '')) and
                    re.fullmatch(r'[0-9a-f]{40}', change.get('configuration', {}).get('commit', '')),
                    'Preprod execution is missing pinned artifact evidence')
        else:
            require(change.get('build', {}).get('runId') and change['build'].get('runName'),
                    'Preprod release lacks actual 3scale execution evidence; complete a fresh release')
    return record


def prepare(config, version, run_id, api_factory=rp.Azure):
    life.target_environment(config, 'prod')
    require(re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+-rc\.[1-9][0-9]*', version), 'Supply source-release-version X.Y.Z-rc.N')
    # Store the chosen RC in preparation identity so retries cannot select different artifacts.
    settings = {**config, 'promotionSource': version}
    def planner(c, inputs, commit, input_hash, scripts):
        record = source_record(c, version, api_factory)
        changes = copy.deepcopy(record['changes'])
        targets = c['promotion']['applications']
        for change in changes:
            if change['type'] == 'application':
                change['promotionTarget'] = copy.deepcopy(targets[change['scope']])
        date = datetime.now(timezone.utc).strftime('%Y-%m-%d')
        return {'schemaVersion': 1, 'release': {'id': version.split('-rc.')[0] + '-' + date,
            'type': 'normal', 'initialBaseline': True, 'workflow': 'promotion', 'environment': 'prod',
            'databaseDependency': record.get('databaseDependency', False)},
            'inputs': {'repository': c['repository'], 'branch': c['revision'], 'commit': commit,
                       'path': c['inputsFile'], 'sha256': input_hash},
            'evidence': {'versioningRevision': c['foundationVersioning']['revision']},
            'promotion': {'sourceRelease': version, 'preprodExecutionHash': fingerprint(record),
                          'preprodApproval': record['approval'], 'argoSync': False}, 'changes': changes}
    return rp.prepare(settings, version.split('-rc.')[0], run_id, api_factory, planner=planner)


def validate(config, manifest, store):
    require(manifest['release']['environment'] == 'prod' and manifest['promotion'].get('argoSync') is False,
            'Promotion must target PROD with Argo sync disabled')
    version = manifest['promotion']['sourceRelease']
    require(manifest['release']['id'].startswith(version.split('-rc.')[0] + '-'), 'PROD version differs from its source RC')
    require(re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+-rc\.[1-9][0-9]*', version), 'Invalid preprod release reference')
    record = store.read('executions/' + version + '/preprod.yaml')
    require(record and record.get('status') == 'gitops-updated' and record.get('environment') == 'preprod' and
            fingerprint(record) == manifest['promotion']['preprodExecutionHash'] and
            record.get('approval') == manifest['promotion']['preprodApproval'],
            'Approved preprod execution evidence is missing or changed')
    expected = copy.deepcopy(record['changes'])
    for change in expected:
        if change['type'] == 'application':
            scope = change['scope']
            target = config['promotion']['applications'][scope]
            require(change['configuration']['repository'] == target['repository'] and
                    change['configuration']['branch'] == target['sourceRevision'] and
                    change['configuration']['file'] == target['sourceFile'], 'Preprod GitOps mapping differs from promotion source')
            change['promotionTarget'] = copy.deepcopy(target)
    require(expected == manifest['changes'], 'Promotion artifacts/targets differ from the completed preprod release')
    life.foundation_preflight(config, manifest)


def child_spec(config, manifest, scope, run_id, namespace):
    rows = [c for c in manifest['changes'] if c.get('scope') == scope]
    require(rows and len({c['configuration']['commit'] for c in rows}) == 1, 'Promotion scope requires one pinned GitOps revision')
    params = {'target-environment': 'prod', 'sync-argocd': 'false',
              'services': ','.join(c['component'] for c in rows),
              'gitops-commit': rows[0]['configuration']['commit'],
              'approved-images': ','.join(c['component'] + '=' + c['imageTag'] for c in rows),
              'approved-digests': ','.join(c['imageDigest'] for c in rows)}
    return {'apiVersion': 'tekton.dev/v1', 'kind': 'PipelineRun',
            'metadata': {'name': 'release-prod-' + scope + '-' + run_id.replace('-', '')[:20], 'namespace': namespace,
                         'labels': {'customer.mofa.gov.sa/release-run': run_id},
                         'annotations': {'customer.mofa.gov.sa/release-inputs': fingerprint(manifest)}},
            'spec': {'pipelineRef': {'name': 'application-' + scope + '-promotion'},
                     'taskRunTemplate': {'serviceAccountName': config['serviceAccount']},
                     'timeouts': {'pipeline': '2h0m0s'},
                     'params': [{'name': k, 'value': v} for k, v in params.items()]}}


def execute(config, manifest, selected, evidence, store, run_id, run_name, cluster, sleep=time.sleep, clock=time.monotonic):
    require(re.fullmatch(r'[0-9a-f-]{36}', run_id), 'Invalid production executor UID')
    validate(config, manifest, store)
    version = manifest['release']['id']
    key = 'executions/' + version + '/prod.yaml'
    previous = store.read(key)
    if previous:
        require(previous.get('approval') == evidence, 'Prior PROD execution belongs to another approval')
        return previous
    store.write({'claims/' + version + '/prod.yaml': {'approval': evidence, 'runId': run_id, 'runName': run_name}})
    children = {}
    for scope in ('backend', 'frontend'):
        if selected[scope]:
            spec = child_spec(config, manifest, scope, run_id, cluster.namespace)
            child = cluster.create(spec)
            rc.verify_child(child, spec)
            children[scope] = spec
            print('Started/reused PROD ' + scope + ': ' + spec['metadata']['name'], flush=True)
    deadline, completed = clock() + 2 * 60 * 60, {}
    while len(completed) < len(children):
        require(clock() < deadline, 'Timed out waiting for production promotion')
        for scope, spec in children.items():
            if scope in completed:
                continue
            run = cluster.get('pipelinerun', spec['metadata']['name'])
            require(run is not None, 'Production promotion child disappeared')
            rc.verify_child(run, spec)
            require(rc.outcome(run) != 'False', 'PROD ' + scope + ' promotion failed; inspect its task logs')
            if rc.outcome(run) == 'True':
                result = rc.results(run)
                params = {p['name']: p['value'] for p in spec['spec']['params']}
                require(result.get('source-commit') == params['gitops-commit'] and
                        result.get('services') == params['services'] and result.get('deployment-status') == 'gitops-updated' and
                        re.fullmatch(r'[0-9a-f]{40}', result.get('gitops-commit', '')),
                        'Production child omitted expected pinned completion evidence')
                completed[scope] = {'runName': run['metadata']['name'], 'runId': run['metadata']['uid'], **result}
        if len(completed) < len(children):
            sleep(10)
    changes = copy.deepcopy(manifest['changes'])
    for change in changes:
        if change['type'] == 'application':
            change['promotionBuild'] = completed[change['scope']]
        else:
            change['promotionStatus'] = 'approved-baseline-reused'
    record = {'schemaVersion': 1, 'environment': 'prod', 'status': 'gitops-updated',
              'deploymentHealth': 'not-checked-argo-disabled', 'approval': evidence,
              'sourceRelease': manifest['promotion']['sourceRelease'], 'runId': run_id, 'runName': run_name,
              'completedAt': datetime.now(timezone.utc).isoformat(), 'changes': changes,
              'databaseDependency': manifest['release'].get('databaseDependency', False), 'databaseExecution': 'external'}
    store.write({key: record})
    return record
