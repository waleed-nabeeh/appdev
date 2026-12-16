"""Approved promotion of completed preprod artifacts through existing promotion pipelines."""
import copy
import hashlib
import importlib.util
from pathlib import Path
import tempfile
from datetime import datetime, timezone
import re
import time

import release_prepare as rp
import release_candidate as rc
import release_lifecycle as life
from foundation_versioning import fingerprint, require, files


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


def foundation_mapping(config):
    target = config.get('promotion', {}).get('foundation')
    require(isinstance(target, dict) and target, 'Configure an explicit 3scale PROD target; there is no implicit preprod fallback')
    return copy.deepcopy(target)


def chart_application(app, target, change):
    loader = importlib.util.spec_from_file_location('release_threescale', Path(__file__).with_name('threescale-ci.py'))
    module = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(module)
    sources = app.get('spec', {}).get('sources') or [app.get('spec', {}).get('source', {})]
    helm = next((source.get('helm', {}) for source in sources if source.get('chart') or source.get('path')), {})
    metadata = app.get('metadata', {})
    require(metadata.get('name') and metadata.get('namespace'), 'PROD Application identity is incomplete')
    settings = {'registry': change['registry'], 'gitopsRepository': target['repository'], 'branch': target['branch'],
                'valuesDirectory': target['directory'], 'applicationName': metadata['name'],
                'argocdNamespace': metadata['namespace'], 'releaseName': helm.get('releaseName', metadata['name'])}
    return module.application_for_chart(app, settings, change['chartVersion'])


def chart_reference(target, change):
    return {'schemaVersion':1, 'chart':change['chart'], 'registry':change['registry'],
            'version':change['chartVersion'], 'digest':change['chartDigest'],
            'valuesFiles':[target['directory'] + '/values.yaml',target['directory'] + '/openapi.yaml']}


def foundation_target(config, changes):
    rows = [c for c in changes if c['type'] == 'application-foundation']
    if not rows:
        return None
    require(len(rows) == 1 and rows[0]['component'] == '3scale', 'Expected one approved 3scale artifact')
    target = foundation_mapping(config)
    if target.get('reuseEnvironment'):
        require(target['reuseEnvironment'] == 'preprod' and all(
            rows[0]['configuration'].get(key) == target.get(key) for key in ('repository', 'branch', 'directory')),
            '3scale PROD reuse mapping differs from the approved preprod baseline; review the environment configuration')
        return target
    require(all(isinstance(target.get(k), str) and target[k] for k in ('repository','branch','directory')),
            'Configure the separate 3scale PROD repository, branch and values directory before PROD Prepare')
    source = rows[0]['configuration']
    require((target['repository'], target['branch']) != (source['repository'], source['branch']),
            'Separate PROD target must not write the preprod GitOps branch')
    git = rp.transport(target['repository'], target['branch'])
    with tempfile.TemporaryDirectory(prefix='release-prod-foundation-plan-') as directory:
        repo = git.checkout(Path(directory))
        for name in ('values.yaml','openapi.yaml'):
            rp.read_yaml(rp.safe_path(repo, target['directory'] + '/' + name), label='Existing PROD ' + name, max_bytes=16 * 1024 * 1024)
        if not target.get('applicationFile'):
            reference_file = target['directory'] + '/chart-reference.yaml'
            reference_path = rp.safe_path(repo,reference_file)
            if reference_path.exists():
                current = rp.read_yaml(reference_path,label='PROD chart reference')
                desired = chart_reference(target,rows[0])
                require(all(current.get(k) == desired[k] for k in ('schemaVersion','chart','registry','valuesFiles')),
                        'Existing PROD chart reference has another chart identity or values mapping')
            return {**target, 'commit': git.git(repo,'rev-parse','HEAD').stdout.strip(),
                    'files': files(rp.safe_path(repo,target['directory'])),
                    'chartReferenceFile':reference_file,
                    'chartReferenceHash':hashlib.sha256(reference_path.read_text().encode()).hexdigest() if reference_path.exists() else None}
        app_path = rp.safe_path(repo, target['applicationFile'])
        app = rp.read_yaml(app_path, label='Existing PROD Argo Application')
        chart_application(app, target, rows[0])
        return {**target, 'commit': git.git(repo,'rev-parse','HEAD').stdout.strip(),
                'files': files(rp.safe_path(repo,target['directory'])),
                'applicationHash': hashlib.sha256(app_path.read_text().encode()).hexdigest()}


def check_foundation_target(config, manifest, record):
    approved = manifest['promotion'].get('foundationTarget')
    rows = [c for c in record['changes'] if c['type'] == 'application-foundation']
    if not rows:
        require(approved is None, 'Unexpected PROD Foundation target')
        return
    configured = foundation_mapping(config)
    require(approved and all(approved.get(k) == v for k,v in configured.items()),
            '3scale PROD target mapping changed after approval; prepare a new promotion')
    if configured.get('reuseEnvironment'):
        require(approved == foundation_target(config, record['changes']), '3scale PROD reuse mapping differs from the approved preprod baseline')
    else:
        require(re.fullmatch(r'[0-9a-f]{40}', approved.get('commit','')) and isinstance(approved.get('files'),dict),
                'PROD Foundation baseline evidence is incomplete')
        require(re.fullmatch(r'[0-9a-f]{64}', approved.get('applicationHash','')) if configured.get('applicationFile') else
                'applicationHash' not in approved, 'PROD Foundation deployment mode differs from the approved plan')


def promote_foundation(config, manifest, store, run_id, write=True):
    target = manifest['promotion'].get('foundationTarget')
    if not target:
        return None
    if target.get('reuseEnvironment'):
        return {'status':'approved-baseline-reused', 'target':target}
    change = next(c for c in manifest['changes'] if c['type'] == 'application-foundation')
    prefix = 'foundation-promotions/' if target.get('applicationFile') else 'foundation-promotions/chart-references/'
    key = prefix + manifest['release']['id'] + '.yaml'
    old = store.read(key)
    identity = fingerprint({'target':target, 'chart':{k:change[k] for k in ('chart','registry','chartVersion','chartDigest')}})
    if old:
        require(old.get('identity') == identity and old.get('runId') == run_id, 'Foundation promotion belongs to another execution')
        return old
    git = rp.transport(target['repository'],target['branch'])
    with tempfile.TemporaryDirectory(prefix='release-prod-foundation-') as directory:
        repo = git.checkout(Path(directory))
        application = bool(target.get('applicationFile'))
        managed_file = target['applicationFile'] if application else target['directory'] + '/chart-reference.yaml'
        if not application:
            require(target.get('chartReferenceFile',managed_file) == managed_file, 'Unexpected PROD chart-reference path')
        path = rp.safe_path(repo,managed_file)
        actual = rp.read_yaml(path,label='PROD chart reference/Application') if path.exists() else None
        if application:
            git.git(repo,'fetch','--depth','1','origin',target['commit'])
            original = git.git(repo,'show',target['commit'] + ':' + managed_file).stdout
            require(hashlib.sha256(original.encode()).hexdigest() == target['applicationHash'], 'Approved PROD Application baseline differs')
            desired = chart_application(rp.yaml.safe_load(original),target,change)
        else:
            desired = chart_reference(target,change)
        require(files(rp.safe_path(repo,target['directory'])) == target['files'], 'PROD environment values changed after approval')
        head = git.git(repo,'rev-parse','HEAD').stdout.strip()
        marker = 'MOFA-Release-Execution: ' + run_id
        if head != target['commit']:
            # Recover a push interrupted before its immutable receipt was recorded.
            require(git.git(repo,'log','-1','--format=%P').stdout.strip() == target['commit'] and
                    marker in git.git(repo,'log','-1','--format=%B').stdout.splitlines() and actual == desired and
                    git.git(repo,'diff','--name-only',target['commit'],'HEAD').stdout.splitlines() == [managed_file],
                    'PROD GitOps moved after approval; refusing to overwrite another change')
        else:
            current_hash = hashlib.sha256(path.read_text().encode()).hexdigest() if path.exists() else None
            if application:
                require(current_hash == target['applicationHash'], 'PROD Application changed after approval')
            elif 'chartReferenceHash' in target:
                require(current_hash == target['chartReferenceHash'], 'PROD chart reference changed after approval')
            if actual != desired and write:
                path.write_text(rp.yaml.safe_dump(desired,sort_keys=False))
                git.git(repo,'add','--',managed_file)
                git.git(repo,'-c','user.name=MOFA Pipeline','-c','user.email=pipelines@mofa.gov.sa','commit',
                        '-m','Promote 3scale ' + manifest['release']['id'],'-m',marker)
                git.git(repo,'push','origin','HEAD:refs/heads/' + target['branch'])
        if not write:
            return {'status':'validated', 'target':target}
        receipt = {'identity':identity,'runId':run_id,'status':'gitops-updated' if application else 'promoted',
                   'gitopsCommit':git.git(repo,'rev-parse','HEAD').stdout.strip(), 'target':target,
                   'chartReferenceFile':managed_file,
                   **{k:change[k] for k in ('chart','registry','chartVersion','chartDigest')}}
        store.write({key:receipt})
        print('3scale PROD reference: ' + target['branch'] + ' / ' + managed_file + ' @ ' + receipt['gitopsCommit'],flush=True)
        return receipt


def prepare(config, version, run_id, api_factory=rp.Azure):
    life.target_environment(config, 'prod')
    require(re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+-rc\.[1-9][0-9]*', version), 'Supply source-release-version X.Y.Z-rc.N')
    # Store the chosen RC in preparation identity so retries cannot select different artifacts.
    settings = {**config, 'promotionSource': version}
    def planner(c, inputs, commit, input_hash, scripts):
        record = source_record(c, version, api_factory)
        require(c.get('releaseType') != 'hotfix' or record.get('releaseType') == 'hotfix',
                'release-type hotfix requires a completed hotfix RC')
        changes = copy.deepcopy(record['changes'])
        targets = c['promotion']['applications']
        for change in changes:
            if change['type'] == 'application':
                change['promotionTarget'] = copy.deepcopy(targets[change['scope']])
        date = datetime.now(timezone.utc).strftime('%Y-%m-%d')
        return {'schemaVersion': 1, 'release': {'id': version.split('-rc.')[0] + '-' + date,
            'type': record.get('releaseType','normal'), 'initialBaseline': True, 'workflow': 'promotion', 'environment': 'prod',
            'databaseDependency': record.get('databaseDependency', False),
            **({'productionBaseline':record['productionBaseline']} if record.get('releaseType') == 'hotfix' else {})},
            'inputs': {'repository': c['repository'], 'branch': c['revision'], 'commit': commit,
                       'path': c['inputsFile'], 'sha256': input_hash},
            'evidence': {'versioningRevision': c['foundationVersioning']['revision']},
            'promotion': {'sourceRelease': version, 'preprodExecutionHash': fingerprint(record),
                          'preprodApproval': record['approval'], 'argoSync': False,
                          'foundationTarget': foundation_target(c, changes)}, 'changes': changes}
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
    check_foundation_target(config, manifest, record)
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


def run_foundation(config, source_version, run_id, run_name, release_version='', execution_id='', api_factory=rp.Azure):
    require(re.fullmatch(r'[0-9a-f-]{36}',run_id), 'Invalid 3scale PROD run UID')
    store = rp.ReleaseCatalog({**config['foundationVersioning'], 'directory':'releases'})
    prior = store.read('component-runs/3scale/prod/' + run_id + '.yaml')
    require(not prior or prior.get('status') != 'validated',
            'This run already completed validation only; start a new promotion run to write the PROD chart reference')
    print('Validating 3scale PROD from ' + ('preprod release: ' + source_version if source_version else 'recorded preprod configuration'),flush=True)
    if release_version:
        print('Verifying production release approval and execution ownership',flush=True)
        require(re.fullmatch(r'[0-9a-f-]{36}',execution_id), 'Approved release execution identity is required')
        pr_id, on_branch = life.version_approval(config,release_version,api_factory)
        manifest, selected, approval, store = life.approved(config,pr_id,api_factory)
        require(fingerprint(manifest) == fingerprint(on_branch) and manifest['release']['workflow'] == 'promotion' and
                manifest['promotion']['sourceRelease'] == source_version and selected['foundation'] == ['3scale'],
                '3scale PROD inputs differ from the approved production release')
        claim = store.read('claims/' + release_version + '/prod.yaml')
        require(claim and claim.get('runId') == execution_id and claim.get('approval') == approval,
                'Production release execution claim is missing or belongs to another worker')
        validate(config,manifest,store)
        receipt = promote_foundation(config,manifest,store,execution_id)
    else:
        require(not execution_id, 'execution-id requires an approved production release')
        plan_key = 'component-plans/3scale/prod/' + run_id + '.yaml'
        plan_identity = fingerprint({'sourceRelease':source_version,'source':config['threeScale'],
                                     'target':foundation_mapping(config)})
        saved = store.read(plan_key)
        if saved:
            require(saved.get('identity') == plan_identity, 'Standalone promotion settings changed; start a new run')
            manifest = saved['manifest']
        else:
            if source_version:
                completed = source_record(config,source_version,api_factory)
            else:
                inputs = {'release':{'type':'normal','initialBaseline':True},
                          'changes':[{'type':'application-foundation','component':'3scale'}]}
                completed = rp.collect(config,inputs,'','',require_source_head=False)
            rows = [c for c in completed['changes'] if c['type'] == 'application-foundation']
            require(len(rows) == 1 and rows[0]['component'] == '3scale', 'Source selection does not include 3scale')
            target = foundation_target(config,rows)
            manifest = {'release':{'id':'standalone-' + run_id}, 'changes':rows,
                        'promotion':{'foundationTarget':target}}
            store.write({plan_key:{'identity':plan_identity,'manifest':manifest}})
        life.foundation_preflight(config,manifest)
        receipt = promote_foundation(config,manifest,store,run_id)
    change = next(c for c in manifest['changes'] if c['type'] == 'application-foundation')
    receipt = {**{k:change[k] for k in ('chart','registry','chartVersion','chartDigest')},
               'gitopsCommit':receipt['target'].get('commit',change['configuration']['commit']), **receipt}
    record = {'runId':run_id,'runName':run_name,'sourceRelease':source_version,
              'sourceConfiguration':change['configuration'],
              'releaseVersion':release_version,'executionId':execution_id,'status':receipt['status'],
              'receipt':receipt}
    key = 'component-runs/3scale/prod/' + run_id + '.yaml'
    store.write({key:record})
    return {'status':receipt['status'],'source-release-version':source_version,
            'chart-version':receipt['chartVersion'],'chart-digest':receipt['chartDigest'],
            'gitops-commit':receipt['gitopsCommit'],'validation-record':'releases/' + key}


def child_spec(config, manifest, scope, run_id, namespace):
    if scope == 'foundation':
        pipeline = 'application-3scale-run'
        params = {'environment':'prod','source-release-version':manifest['promotion']['sourceRelease'],
                  'release-version':manifest['release']['id'],'execution-id':run_id}
    else:
        pipeline = 'application-' + scope + '-promotion'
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
            'spec': {'pipelineRef': {'name': pipeline},
                     'taskRunTemplate': {'serviceAccountName': config['serviceAccount']},
                     'timeouts': {'pipeline': '2h0m0s'},
                     'params': [{'name': k, 'value': v} for k, v in params.items()]}}


def execute(config, manifest, selected, evidence, store, run_id, run_name, cluster, sleep=time.sleep, clock=time.monotonic):
    require(re.fullmatch(r'[0-9a-f-]{36}', run_id), 'Invalid production executor UID')
    validate(config, manifest, store)
    target = manifest['promotion'].get('foundationTarget')
    if target:
        print('3scale PROD GitOps target: ' + target['repository'] + ' / ' + target['branch'] + ' / ' + target['directory'], flush=True)
    version = manifest['release']['id']
    key = 'executions/' + version + '/prod.yaml'
    previous = store.read(key)
    if previous:
        require(previous.get('approval') == evidence, 'Prior PROD execution belongs to another approval')
        return previous
    store.write({'claims/' + version + '/prod.yaml': {'approval': evidence, 'runId': run_id, 'runName': run_name}})
    promote_foundation(config, manifest, store, run_id, write=False)
    children = {}
    for scope in ('backend', 'frontend', 'foundation'):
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
                if scope == 'foundation':
                    path = result.get('validation-record','')
                    require(path == 'releases/component-runs/3scale/prod/' + run['metadata']['uid'] + '.yaml',
                            '3scale PROD worker omitted its exact validation record')
                    proof = store.read(path.removeprefix('releases/'))
                    receipt = proof.get('receipt',{}) if proof else {}
                    approved = next(c for c in manifest['changes'] if c['type']=='application-foundation')
                    require(proof and proof.get('runId') == run['metadata']['uid'] and
                            proof.get('runName') == run['metadata']['name'] and proof.get('executionId') == run_id and
                            proof.get('sourceRelease') == params['source-release-version'] and
                            proof.get('releaseVersion') == version and receipt.get('target') == manifest['promotion']['foundationTarget'] and
                            receipt.get('chartVersion') == approved['chartVersion'] and receipt.get('chartDigest') == approved['chartDigest'] and
                            result.get('chart-version') == approved['chartVersion'] and result.get('chart-digest') == approved['chartDigest'] and
                            result.get('status') == receipt.get('status') and result.get('gitops-commit') == receipt.get('gitopsCommit') and
                            result.get('source-release-version') == params['source-release-version'] and
                            receipt.get('status') in ('promoted','gitops-updated','approved-baseline-reused'),
                            '3scale PROD worker result differs from its approved release')
                    completed[scope] = {'runName':run['metadata']['name'],'runId':run['metadata']['uid'],'receipt':receipt}
                    continue
                require(result.get('source-commit') == params['gitops-commit'] and
                        result.get('services') == params['services'] and result.get('deployment-status') == 'gitops-updated' and
                        re.fullmatch(r'[0-9a-f]{40}', result.get('gitops-commit', '')),
                        'Production child omitted expected pinned completion evidence')
                completed[scope] = {'runName': run['metadata']['name'], 'runId': run['metadata']['uid'], **result}
        if len(completed) < len(children):
            sleep(10)
    foundation_run = completed.get('foundation')
    foundation_receipt = foundation_run['receipt'] if foundation_run else None
    changes = copy.deepcopy(manifest['changes'])
    for change in changes:
        if change['type'] == 'application':
            change['promotionBuild'] = completed[change['scope']]
        else:
            change['promotionStatus'] = foundation_receipt['status']
            change['promotion'] = foundation_receipt
            change['promotionRun'] = {k:foundation_run[k] for k in ('runName','runId')}
    record = {'schemaVersion': 1, 'environment': 'prod',
              'status': 'gitops-updated',
              'deploymentHealth': 'not-checked-argo-disabled', 'approval': evidence,
              'sourceRelease': manifest['promotion']['sourceRelease'], 'runId': run_id, 'runName': run_name,
              'completedAt': datetime.now(timezone.utc).isoformat(), 'changes': changes,
              'databaseDependency': manifest['release'].get('databaseDependency', False), 'databaseExecution': 'external'}
    if manifest['release'].get('type') == 'hotfix':
        record['releaseType'] = 'hotfix'
        record['productionBaseline'] = copy.deepcopy(manifest['release']['productionBaseline'])
    store.write({key: record})
    return record


if __name__ == '__main__':
    import os
    try:
        configuration = rp.read_yaml(Path('/configuration/config.yaml'),projected_root=Path('/configuration'))
        result = run_foundation(configuration,os.environ['SOURCE_RELEASE_VERSION'],os.environ['RUN_ID'],
            os.environ['RUN_NAME'],os.environ.get('RELEASE_VERSION',''),os.environ.get('EXECUTION_ID',''))
        for name,value in result.items():
            (Path('/tekton/results')/name).write_text(value)
        print('3scale PROD ' + result['status'] + '; chart ' + result['chart-version'] + ' ' + result['chart-digest'],flush=True)
    except Exception as error:
        print('3scale PROD failed: ' + (str(error) if isinstance(error,ValueError) else
              'check approved release, PROD configuration and repository/registry access'),flush=True)
        raise SystemExit(1)
