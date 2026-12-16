"""Approval-first preprod execution and production artifact promotion."""
import copy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import yaml

import release_prepare as rp
import release_candidate as rc
from foundation_versioning import fingerprint, require, files


def target_environment(config, requested):
    require(requested in ('preprod', 'prod', 'dr'), 'Choose target-environment preprod, prod or dr')
    require(requested != 'dr', 'Combined DR promotion is not enabled yet')
    if requested == 'prod':
        require(config.get('promotion', {}).get('enabled') is True, 'Production promotion is not configured')
        return requested
    require(config.get('environment', 'preprod') == requested,
            'Requested environment differs from the installed release target mapping')
    return requested


def plan(config, inputs, commit, input_hash, scripts):
    environment = target_environment(config, config.get('environment', 'preprod'))
    require(inputs.get('release', {}).get('environment', environment) == environment,
            'Release input environment differs from target-environment; review the selection before preparing')
    selected = rc.validate_selection(config, inputs)
    manifest = {'schemaVersion': 1, 'release': {'type': 'normal', 'initialBaseline': True,
                'databaseDependency': inputs['release'].get('databaseDependency', False) or bool(scripts), 'databaseScripts': scripts},
                'inputs': {'repository': config['repository'], 'branch': config['revision'], 'commit': commit,
                           'path': config['inputsFile'], 'sha256': input_hash}, 'evidence': {}, 'changes': []}
    if selected['foundation']:
        c = config['threeScale']
        source = rp.transport(c['sourceRepository'], c['sourceRevision'])
        with tempfile.TemporaryDirectory(prefix='release-foundation-source-plan-') as directory:
            repo = source.checkout(Path(directory))
            source_commit = source.git(repo, 'rev-parse', 'HEAD').stdout.strip()
            chart = rp.read_yaml(rp.safe_path(repo, 'charts/threescale-crs/Chart.yaml'), label='3scale source Chart.yaml')
        version = str(chart.get('version', ''))
        require(chart.get('name') == 'threescale-crs' and
                re.fullmatch(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(-[0-9A-Za-z.-]+)?', version),
                'Source chart must be threescale-crs with an approved SemVer')
        gitops = rp.transport(c['gitopsRepository'], c['branch'])
        with tempfile.TemporaryDirectory(prefix='release-foundation-target-plan-') as directory:
            repo = gitops.checkout(Path(directory))
            target_commit = gitops.git(repo, 'rev-parse', 'HEAD').stdout.strip()
            hashes = files(rp.safe_path(repo, c['valuesDirectory']))
        manifest['changes'].append({'type':'application-foundation', 'component':'3scale',
            'buildAfterApproval':True, 'chart':'threescale-crs', 'registry':c['registry'], 'chartVersion':version,
            'source':{'repository':c['sourceRepository'], 'branch':c['sourceRevision'], 'commit':source_commit},
            'configuration':{'repository':c['gitopsRepository'], 'branch':c['branch'], 'directory':c['valuesDirectory'],
                             'commit':target_commit, 'files':hashes}, 'changeType':'initial'})
    manifest['release']['workflow'] = 'approval-first'
    manifest['release']['environment'] = environment
    manifest['evidence']['versioningRevision'] = config['foundationVersioning']['revision']
    for scope in ('backend', 'frontend'):
        if not selected[scope]:
            continue
        settings = config['applications'][scope]
        source = rp.transport(settings['sourceRepository'], settings['sourceRevision'])
        with tempfile.TemporaryDirectory(prefix='release-plan-') as directory:
            head = source.git(Path(directory), 'ls-remote', '--exit-code', source.url,
                              'refs/heads/' + settings['sourceRevision']).stdout.split()
        require(len(head) == 2 and re.fullmatch(r'[0-9a-f]{40}', head[0]), 'Cannot capture application source')
        for name in selected[scope]:
            manifest['changes'].append({'type': 'application', 'scope': scope, 'component': name,
                'source': {'repository': settings['sourceRepository'], 'branch': settings['sourceRevision'], 'commit': head[0]},
                'buildEnvironment': settings['env'], 'imageRepository': settings['imageRepository'],
                'configuration': copy.deepcopy(settings['gitops'])})
    return manifest


def validate_approval(pr, config, pr_id, evaluations):
    require(str(pr.get('pullRequestId')) == str(pr_id) and pr.get('repository', {}).get('remoteUrl') == config['repository'] and
            pr.get('targetRefName') == 'refs/heads/' + config['revision'] and not pr.get('forkSource') and not pr.get('isDraft'),
            'Release approval PR identity differs')
    require(pr.get('status') == 'completed' and pr.get('mergeStatus') == 'succeeded' and
            not pr.get('completionOptions', {}).get('bypassPolicy', False), 'Release PR must be merged successfully without policy bypass')
    match = re.fullmatch(r'refs/heads/release/proposals/([a-zA-Z0-9-]{1,100})', pr.get('sourceRefName', ''))
    require(match is not None, 'PR is not a generated release proposal')
    require(all(re.fullmatch(r'[0-9a-f]{40}', pr.get(k, {}).get('commitId', '')) for k in ('lastMergeSourceCommit', 'lastMergeCommit')),
            'Azure omitted exact approved/merged commits')
    reviewers = pr.get('reviewers', [])
    creator = pr.get('createdBy', {}).get('id')
    require(creator and any(r.get('id') != creator and not r.get('isContainer', False) and r.get('vote', 0) >= 10 for r in reviewers), 'An independent approving reviewer is required')
    require(not any(r.get('vote', 0) < 0 or (r.get('isRequired') and r.get('vote', 0) < 10) for r in reviewers), 'A reviewer rejected or required approval is missing')
    for identity in config.get('reviewers', []):
        require(any(r.get('id') == identity and r.get('id') != creator and r.get('vote', 0) >= 10 for r in reviewers), 'Configured release reviewer has not approved')
    # Azure can report policies which do not apply to this PR; they are not failed gates.
    blocking = [e for e in evaluations if e.get('configuration', {}).get('isBlocking') is True and
                e['configuration'].get('isEnabled') is True and e.get('status') != 'notApplicable']
    require(blocking, 'No applicable enabled Required Azure policy evaluation was returned for this PR on ocp '
            '(evaluations returned: ' + str(len(evaluations)) + '). Configure the ocp minimum-reviewer branch policy, '
            'then prepare and approve a new release PR; Completed alone is insufficient')
    pending = [e for e in blocking if e.get('status') != 'approved']
    if pending:
        statuses = {'queued', 'running', 'approved', 'rejected', 'broken'}
        details = []
        for evaluation in pending:
            policy_id = str(evaluation.get('configuration', {}).get('id', ''))
            policy_id = policy_id if re.fullmatch(r'[0-9]{1,20}', policy_id) else 'unknown'
            status = evaluation.get('status')
            details.append('policy ' + policy_id + ': ' + (status if status in statuses else 'unknown'))
        raise ValueError('Required Azure policy evaluations are not approved: ' + ', '.join(details) +
                         '. Check this PR Policies tab; queued/running policies must finish, rejected/broken policies must be resolved')
    def reviewer_settings_ok(evaluation):
        settings = evaluation['configuration'].get('settings', {})
        count = settings.get('minimumApproverCount')
        return (isinstance(count, int) and not isinstance(count, bool) and count >= 1 and
                settings.get('resetOnSourcePush') is True and settings.get('creatorVoteCounts') is False)
    if not any(reviewer_settings_ok(e) for e in blocking):
        # Report only known boolean/count fields; never dump PRs, identities or server payloads.
        keys = ('minimumApproverCount', 'creatorVoteCounts', 'resetOnSourcePush',
                'resetRejectionsOnSourcePush', 'requireVoteOnLastIteration', 'requireVoteOnEachIteration')
        details = []
        for evaluation in blocking[:10]:
            configuration = evaluation['configuration']
            identity = str(configuration.get('id', ''))
            identity = identity if re.fullmatch(r'[0-9]{1,20}', identity) else 'unknown'
            flags = []
            for key in keys:
                value = configuration.get('settings', {}).get(key)
                text = ('unset' if value is None else str(value).lower() if isinstance(value, bool) else
                        str(value) if isinstance(value, int) and 0 <= value <= 100000 else 'nonstandard')
                flags.append(key + '=' + text)
            details.append('policy ' + identity + ' [' + ', '.join(flags) + ']')
        raise ValueError('Reviewer policy settings mismatch. Expected minimumApproverCount>=1, '
                         'creatorVoteCounts=false, resetOnSourcePush=true. Azure returned: ' + '; '.join(details))
    return match.group(1)


def approved(config, pr_id, api_factory=rp.Azure):
    require(re.fullmatch(r'[1-9][0-9]{0,9}', str(pr_id)), 'Enter the release approval PR number')
    require(config['revision'] == 'ocp', 'Release approval target must be ocp')
    git = rp.transport(config['repository'], config['revision'])
    api = api_factory(git, config.get('apiVersion', '6.0'))
    pr = api.call('GET', '/pullrequests/' + str(pr_id))
    project = pr.get('repository', {}).get('project', {}).get('id', '')
    require(re.fullmatch(r'[0-9a-fA-F-]{36}', project), 'Azure omitted the PR project identity')
    policy = copy.copy(api)
    policy.base = api.base.split('/_apis/git/repositories/', 1)[0] + '/_apis/policy'
    policy.api_version = '6.0-preview.1'
    evaluations = policy.call('GET', '/evaluations', query={
        'artifactId': 'vstfs:///CodeReview/CodeReviewId/' + project + '/' + str(pr_id)}).get('value', [])
    request_id = validate_approval(pr, config, pr_id, evaluations)
    store = rp.ReleaseCatalog({**config['foundationVersioning'], 'directory': 'releases'})
    reservation = store.request(request_id)
    require(reservation is not None, 'Approved proposal has no immutable candidate reservation')
    manifest = reservation['manifest']
    version = manifest.get('release', {}).get('id', '')
    promotion = manifest['release'].get('workflow') == 'promotion'
    require((re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+-[0-9]{4}-[0-9]{2}-[0-9]{2}' if promotion else r'[0-9]+\.[0-9]+\.[0-9]+-rc\.[0-9]+', version)) and
            manifest['release'].get('workflow') in ('approval-first', 'promotion') and manifest['release'].get('initialBaseline') is True,
            'Use an approval-first initial release plan; artifact-first trial proposals cannot be executed here')
    require(manifest.get('evidence', {}).get('versioningRevision') == config['foundationVersioning']['revision'], 'Versioning branch differs from approved plan')
    require(manifest['release'].get('environment'),
            'Approved manifest has no target environment; create a fresh Prepare PR after the chart update')
    target_environment(config, manifest['release']['environment'])
    require(manifest['release']['environment'] == ('prod' if promotion else 'preprod'), 'Release workflow differs from target environment')
    path = 'releases/' + version + '/release.yaml'
    with tempfile.TemporaryDirectory(prefix='release-approval-') as directory:
        repo = git.checkout(Path(directory))
        payloads = []
        for key in ('lastMergeSourceCommit', 'lastMergeCommit'):
            sha = pr[key]['commitId']
            git.git(repo, 'fetch', '--depth', '1', 'origin', sha)
            payloads.append(git.git(repo, 'show', sha + ':' + path).stdout)
        require(payloads[0] == payloads[1] and fingerprint(yaml.safe_load(payloads[1])) == fingerprint(manifest),
                'Merged manifest differs from the approved source or immutable reservation')
    inputs = {'release': manifest['release'], 'changes': manifest['changes']}
    selected = rc.validate_selection(config, inputs)
    for scope in (() if promotion else ('backend', 'frontend')):
        rows = [c for c in manifest['changes'] if c.get('scope') == scope]
        settings = config['applications'][scope]
        require(all(c.get('configuration') == settings['gitops'] and c.get('buildEnvironment') == settings['env'] and
                    c.get('imageRepository') == settings['imageRepository'] and
                    c['source']['repository'] == settings['sourceRepository'] and c['source']['branch'] == settings['sourceRevision'] and
                    re.fullmatch(r'[0-9a-f]{40}', c['source']['commit']) for c in rows), 'Application source mapping differs from approved plan')
        require(len({fingerprint(c['source']) for c in rows}) <= 1, 'One scope cannot have multiple source revisions')
    evidence = {'prId': str(pr_id), 'manifestRepository': config['repository'], 'manifestPath': path,
                'manifestCommit': pr['lastMergeCommit']['commitId'], 'approvedSourceCommit': pr['lastMergeSourceCommit']['commitId'],
                'manifestHash': fingerprint(manifest), 'releaseId': version}
    return manifest, selected, evidence, store


def release_branch(settings, source, version, api_factory=rp.Azure):
    branch = 'release/' + version
    api = api_factory(rp.transport(settings['sourceRepository'], source['branch']))
    name = 'refs/heads/' + branch
    rows = api.call('GET', '/refs', query={'filter': 'heads/' + branch}).get('value', [])
    exact = [r for r in rows if r.get('name') == name]
    if exact:
        require(len(exact) == 1 and exact[0].get('objectId') == source['commit'], 'Existing release branch points to another commit')
    else:
        result = api.call('POST', '/refs', body=[{'name': name, 'oldObjectId': '0'*40, 'newObjectId': source['commit']}])
        require(len(result.get('value', [])) == 1 and result['value'][0].get('success') is True,
                'Cannot create release branch; check source repository Create branch permission')
    return {**source, 'branch': branch}


def foundation_preflight(config, manifest):
    rows = [c for c in manifest['changes'] if c['type'] == 'application-foundation']
    for c in rows:
        require(c['component'] == '3scale' and c['chart'] == 'threescale-crs' and c['registry'] == config['threeScale']['registry'], 'Unexpected approved Foundation artifact')
        target = c['configuration']
        require((target['repository'], target['branch'], target['directory']) == (config['threeScale']['gitopsRepository'],
                config['threeScale']['branch'], config['threeScale']['valuesDirectory']), 'Foundation target differs from configured trial')
        git = rp.transport(target['repository'], target['branch'])
        with tempfile.TemporaryDirectory(prefix='release-foundation-check-') as directory:
            repo = git.checkout(Path(directory))
            require(git.git(repo, 'rev-parse', 'HEAD').stdout.strip() == target['commit'] and
                    files(rp.safe_path(repo, target['directory'])) == target['files'],
                    'Foundation GitOps changed after approval; prepare a new plan')
        if c.get('buildAfterApproval') is True:
            source = c.get('source', {})
            require(manifest['release'].get('workflow') == 'approval-first' and
                    (source.get('repository'), source.get('branch')) ==
                    (config['threeScale']['sourceRepository'], config['threeScale']['sourceRevision']) and
                    re.fullmatch(r'[0-9a-f]{40}', source.get('commit','')) and
                    re.fullmatch(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(-[0-9A-Za-z.-]+)?', str(c.get('chartVersion',''))) and
                    'chartDigest' not in c and 'chartSource' not in c,
                    'Invalid approved 3scale source build plan')
            continue
        with tempfile.TemporaryDirectory(prefix='release-chart-check-') as directory:
            result = subprocess.run(['helm', 'pull', c['registry'] + '/' + c['chart'], '--version', c['chartVersion'],
                                     '--destination', directory], capture_output=True, text=True, timeout=180)
            require(result.returncode == 0 and 'Digest: ' + c['chartDigest'] in result.stdout + result.stderr,
                    'Approved Foundation chart is unavailable or its digest changed')
    return rows


def version_approval(config, version, api_factory=rp.Azure):
    require(re.fullmatch(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)-(?:rc\.[1-9][0-9]*|[0-9]{4}-[0-9]{2}-[0-9]{2})', version),
            'Enter the prepared RC or production release version')
    require(config['revision'] == 'ocp', 'Release execution reads only ocp')
    git = rp.transport(config['repository'], config['revision'])
    path = 'releases/' + version + '/release.yaml'
    with tempfile.TemporaryDirectory(prefix='release-version-') as directory:
        repo = git.checkout(Path(directory))
        manifest = rp.read_yaml(rp.safe_path(repo, path), label='Merged release manifest')
    require(manifest.get('release', {}).get('id') == version and
            manifest['release'].get('workflow') in ('approval-first', 'promotion'), 'Release is not an approval-first plan')
    request = manifest.get('preparation', {}).get('runId', '')
    require(re.fullmatch(r'[a-zA-Z0-9-]{1,100}', request), 'Invalid release preparation identity')
    api = api_factory(git, config.get('apiVersion', '6.0'))
    rows = api.call('GET', '/pullrequests', query={
        'searchCriteria.status': 'completed',
        'searchCriteria.sourceRefName': 'refs/heads/release/proposals/' + request,
        'searchCriteria.targetRefName': 'refs/heads/ocp', '$top': 2}).get('value', [])
    require(len(rows) == 1 and re.fullmatch(r'[1-9][0-9]{0,9}', str(rows[0].get('pullRequestId', ''))),
            'Exactly one completed release approval PR is required')
    return str(rows[0]['pullRequestId']), manifest


def execute_version(config, version, run_id, run_name, cluster, api_factory=rp.Azure):
    pr_id, manifest = version_approval(config, version, api_factory)
    return execute(config, pr_id, run_id, run_name, cluster, api_factory,
                   expected_version=version, expected_hash=fingerprint(manifest))


def execute(config, pr_id, run_id, run_name, cluster, api_factory=rp.Azure,
            expected_version=None, expected_hash=None, expected_merge=None):
    manifest, selected, evidence, store = approved(config, pr_id, api_factory)
    version = manifest['release']['id']
    require(expected_merge is None or evidence['manifestCommit'] == expected_merge,
            'Webhook merge commit differs from the approved PR')
    require(expected_version is None or (version == expected_version and fingerprint(manifest) == expected_hash),
            'Release on ocp differs from its approved manifest')
    environment = target_environment(config, manifest['release']['environment'])
    if manifest['release'].get('workflow') == 'promotion':
        import release_promotion
        return release_promotion.execute(config, manifest, selected, evidence, store, run_id, run_name, cluster)
    key = 'executions/' + version + '/' + environment + '.yaml'
    previous = store.read(key)
    if previous:
        require(previous['approval'] == evidence, 'Prior execution belongs to another approved manifest')
        require(not selected['foundation'] or any(c.get('type') == 'application-foundation' and
                c.get('component') == '3scale' and c.get('build', {}).get('runName') and
                c.get('build', {}).get('runId') for c in previous.get('changes', [])),
                'Completed release predates approved 3scale execution; prepare a new release')
        return previous
    # One owner per approved candidate prevents concurrent rebuild/redeployment.
    store.write({'claims/' + version + '/' + environment + '.yaml': {'approval': evidence, 'runId': run_id, 'runName': run_name}})
    foundation = foundation_preflight(config, manifest)
    saved = {'inputsCommit': manifest['inputs']['commit'], 'inputsHash': manifest['inputs']['sha256'],
             'selected': selected, 'sources': {}}
    for scope in ('backend', 'frontend'):
        rows = [c for c in manifest['changes'] if c.get('scope') == scope]
        if rows:
            saved['sources'][scope] = release_branch(config['applications'][scope], rows[0]['source'], version, api_factory)
    if foundation:
        require(len(foundation) == 1, 'Release must contain one approved 3scale entry')
        saved['sources']['foundation'] = copy.deepcopy(foundation[0]['source'])
        saved['approvedFoundation'] = copy.deepcopy(foundation[0])
    # All selected scopes launch only after approval and Foundation preflight.
    proof = rc.build_all(config, saved, run_id, cluster) if any(saved['selected'].values()) else {
        'inputsCommit': saved['inputsCommit'], 'inputsHash': saved['inputsHash'], 'selected': saved['selected'], 'sources': {}, 'runs': {}}
    completed_manifest = rc.collect_combined(config, {'release': manifest['release'], 'changes': manifest['changes']},
        manifest['inputs']['commit'], manifest['inputs']['sha256'], manifest['release'].get('databaseScripts', []), proof)
    if foundation:
        completed = next(c for c in completed_manifest['changes'] if c['type'] == 'application-foundation')
        planned = foundation[0].get('buildAfterApproval') is True
        fields = ('chart', 'registry', 'chartVersion', 'source') if planned else (
            'chart', 'registry', 'chartVersion', 'chartDigest', 'chartSource', 'source', 'configuration')
        for field in fields:
            require(completed[field] == foundation[0][field], 'Executed 3scale result differs from the approved manifest')
        if planned:
            require(all(completed['configuration'][k] == foundation[0]['configuration'][k]
                        for k in ('repository','branch','directory')),
                    'Executed 3scale GitOps target differs from approval')
        completed['build'] = proof['runs']['foundation']
    # Verify the completed catalog-backed output, including current GitOps and OCI digest.
    foundation_preflight(config, {**manifest, 'changes':completed_manifest['changes']})
    record = {'schemaVersion': 1, 'environment': environment, 'status': 'gitops-updated', 'deploymentHealth': 'not-checked-argo-disabled',
              'approval': evidence, 'runId': run_id, 'runName': run_name,
              'completedAt': datetime.now(timezone.utc).isoformat(), 'changes': completed_manifest['changes'],
              'databaseDependency': manifest['release'].get('databaseDependency', False), 'databaseExecution': 'external'}
    store.write({key: record})
    return record


def main():
    config = rp.read_yaml(Path('/configuration/config.yaml'), projected_root=Path('/configuration'))
    stage = os.environ['RELEASE_STAGE']
    if stage == 'plan':
        environment = target_environment(config, os.environ.get('TARGET_ENVIRONMENT', config.get('environment', 'preprod')))
        config = {**config, 'environment': environment}
        print('Preparing release for environment: ' + environment, flush=True)
        if environment == 'prod':
            import release_promotion
            source_version = os.environ.get('SOURCE_RELEASE_VERSION', '')
            require(not os.environ.get('BASE_VERSION') or os.environ['BASE_VERSION'] == source_version.split('-rc.')[0],
                    'For PROD, leave base-version empty or match the source RC base version')
            result = release_promotion.prepare(config, os.environ.get('SOURCE_RELEASE_VERSION', ''), os.environ['RUN_ID'])
        else:
            require(not os.environ.get('SOURCE_RELEASE_VERSION'), 'source-release-version is only used for PROD promotion')
            result = rp.prepare(config, os.environ['BASE_VERSION'], os.environ['RUN_ID'], planner=plan)
        for name, value in result.items():
            (Path('/tekton/results') / name).write_text(value)
    else:
        version, pr_id = os.environ.get('RELEASE_VERSION', ''), os.environ.get('PR_ID', '')
        require(bool(version) != bool(pr_id), 'Supply release-version or pr-id, not both')
        cluster = rc.Cluster(os.environ['RUN_NAMESPACE'])
        if version:
            record = execute_version(config, version, os.environ['RUN_ID'], os.environ['RUN_NAME'], cluster)
        else:
            merge = os.environ.get('MERGE_COMMIT', '')
            require(not merge or re.fullmatch(r'[0-9a-f]{40}', merge), 'Invalid webhook merge commit')
            record = execute(config, pr_id, os.environ['RUN_ID'], os.environ['RUN_NAME'], cluster, expected_merge=merge or None)
        Path('/tekton/results/release-version').write_text(record['approval']['releaseId'])
        Path('/tekton/results/execution-record').write_text('releases/executions/' + record['approval']['releaseId'] + '/' + record['environment'] + '.yaml')
        print('Approved release recorded: ' + record['approval']['releaseId'] + '; status: ' + record['status'] + '; deployment health not checked', flush=True)


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print('Release lifecycle failed: ' + (str(error) if isinstance(error, ValueError) else
              'check approval, branch policies, repository/registry permissions and child run logs'), flush=True)
        raise SystemExit(1)
