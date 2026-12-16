#!/usr/bin/env ruby
require 'yaml'
require 'json'
require 'open3'
require 'tmpdir'

Dir.chdir(File.expand_path('../..', __dir__))
def check(ok, message)
  raise message unless ok
end
command = ['helm', 'template', 'release-pipeline', 'pipelines/chart', '-n', 'devops',
           '-f', 'config/application-build/values.yaml', '--set', 'releaseLifecycle.triggers.credentials.create=false']
output, error, status = Open3.capture3(*command)
check(status.success?, error)
documents = YAML.load_stream(output).compact
keys = documents.map { |d| [d['kind'], d.dig('metadata', 'namespace'), d.dig('metadata', 'name')] }
check(keys.uniq.size == keys.size, 'Duplicate resources in combined values render')
get = lambda do |kind, name|
  documents.find { |d| d['kind'] == kind && d.dig('metadata', 'name') == name } || raise("Missing #{kind}/#{name}")
end
def check_parameter_schema(parameters, owner)
  parameters.each do |parameter|
    unknown = parameter.keys - %w[name type description default properties enum]
    check(unknown.empty?, "Unknown parameter schema fields in #{owner}/#{parameter['name']}: #{unknown.join(', ')}")
    check(!parameter.key?('description') || parameter['description'].is_a?(String), "Parameter description must be a string in #{owner}")
  end
end
tasks = documents.select { |d| d['kind'] == 'Task' }.to_h { |d| [d['metadata']['name'], d['spec']] }
documents.select { |d| d['kind'] == 'Pipeline' }.each do |pipeline|
  spec = pipeline['spec']
  check_parameter_schema(spec.fetch('params', []), pipeline['metadata']['name'])
  spec.fetch('tasks', []).each do |task|
    definition = task['taskSpec'] || tasks.fetch(task.dig('taskRef', 'name'))
    check_parameter_schema(definition.fetch('params', []), task['name'])
    supplied = task.fetch('params', []).map { |p| p['name'] }
    declared = definition.fetch('params', []).map { |p| p['name'] }
    check((supplied - declared).empty?, "Unknown param in #{task['name']}")
    definition.fetch('params', []).reject { |p| p.key?('default') }.each do |p|
      check(supplied.include?(p['name']), "Missing required parameter #{p['name']}")
    end
    definition.fetch('workspaces', []).reject { |w| w['optional'] }.each do |w|
      binding = task.fetch('workspaces', []).find { |b| b['name'] == w['name'] }
      check(binding && spec.fetch('workspaces', []).any? { |p| p['name'] == binding['workspace'] }, "Missing workspace #{w['name']}")
    end
    task.fetch('runAfter', []).each { |name| check(spec['tasks'].any? { |t| t['name'] == name }, 'Missing task dependency') }
  end
  spec.to_json.scan(/\$\(tasks\.([^.]+)\.results\.([^)]+)\)/).each do |producer, result|
    producer_task = spec['tasks'].find { |t| t['name'] == producer }
    definition = producer_task && (producer_task['taskSpec'] || tasks.fetch(producer_task.dig('taskRef', 'name')))
    check(definition && definition.fetch('results', []).any? { |r| r['name'] == result.split('.')[0] }, 'Invalid task result reference')
  end
end

expected_pipelines = %w[application-backend-build application-backend-build-fanout application-backend-promotion application-frontend-build application-frontend-build-fanout application-frontend-promotion application-keycloak-build application-keycloak-run application-foundation-ci application-helm-chart-publish application-3scale-ci application-3scale-run application-3scale-promotion application-release-prepare application-release-run application-release-run-workflow application-coverity-server-check]
check(documents.select { |d| d['kind'] == 'Pipeline' }.map { |d| d.dig('metadata', 'name') }.sort == expected_pipelines.sort, 'Install only supported build, promotion and R2 pipelines')

runs = YAML.load_stream(File.read('config/application-build/dispatches.yaml')).compact
check(runs.size == 2, 'Expected two dispatcher TaskRun examples')
%w[backend frontend].each do |scope|
  front = scope == 'frontend'
  config = JSON.parse(get.call('ConfigMap', scope + '-dispatch-config')['data']['config.json'])
  check(config['sourceUrl'].end_with?('/UnifiedVisaPlatform.' + (front ? 'Frontend' : 'Backend')), 'Use actual application repository')
  check(config['targetBranch'] == 'preprod', 'PR checks must target preprod')
  check(config['scope'] == scope && config['catalog'].size == (front ? 3 : 17), 'Incorrect allowed catalog')
  check(config['fanoutPipeline'] == "application-#{scope}-build-fanout" && config['npmAuth'] == front, 'Incorrect build scope/workspaces')
  check(config['workspaceSize'] == '3Gi', 'Incorrect storage settings')
  check(config['testsEnabled'] == false, 'Unit tests remain disabled by customer request')
  check(config['applicationNamePrefix'] == 'pre-' && config['applicationNameSuffix'] == '', 'GitOps must target pre- application names')
  gitops_apps = YAML.load_file("tests/fixtures/application-values/#{scope}-preproduction.yaml").fetch('argocd-applications').fetch('applications')
  config['catalog'].each do |service|
    next unless gitops_apps.key?('pre-' + service['name']) # Historical deployment fixture covers the original service set.
    image = gitops_apps.fetch('pre-' + service['name']).fetch('overrideValues').fetch('image')
    check(image['repository'] == config['imageRepository'] + '/' + service['name'], 'Preproduction image repository mismatch')
  end
  check(documents.none? { |d| d['kind'] == 'Pipeline' && d.dig('metadata', 'name') == "application-#{scope}-dispatch" }, 'No parent dispatcher PipelineRun')
  check(documents.none? { |d| d['kind'] == 'Pipeline' && d.dig('metadata', 'name') == "application-#{scope}-service-build" }, 'No per-service child PipelineRuns')
  fanout = get.call('Pipeline', config['fanoutPipeline'])['spec']
  defaults = fanout['params'].to_h { |p| [p['name'], p['default']] }
  check(defaults['source-revision'] == 'preprod', 'Both customer scopes must build from preprod')
  check(defaults['source-url'] == config['sourceUrl'] && defaults['env'] == 'dev', 'Missing Pipeline source-url/env defaults')
  check(defaults['services'] == config['catalog'].map { |s| s['name'] }.join(','), 'Missing Pipeline services default')
  check(!defaults.key?('build-args'), 'Expose env instead of a build argument parameter')
  versioned = config.dig('versioning', 'enabled')
  updater_task = fanout['tasks'].find { |t| t['name'] == 'update-gitops' }
  check(updater_task && !updater_task.key?('when'), 'GitOps must be in the main fanout')
  check(fanout['tasks'].last['name'] == (versioned ? 'record-versions' : 'update-gitops'), 'Wrong final stage')
  config['catalog'].each do |service|
    name = service['name']
    stages = %w[clone] + (config['testsEnabled'] ? ['test'] : []) + %w[coverity build scan gate sign]
    lane = [versioned ? 'reserve-versions' : 'resolve-source'] + stages.map { |stage| "#{stage}-#{name}" }
    lane.each_cons(2) { |a, b| check(fanout['tasks'].find { |t| t['name'] == b }['runAfter'] == [a], 'Broken working lane') }
    unit = fanout['tasks'].find { |t| t['name'] == 'test-' + name }
    if config['testsEnabled']
      check(unit && unit.dig('taskRef', 'name') == 'unit-test-dmz' && !unit.key?('onError'), 'Enabled VM unit tests must block on failure')
    else
      check(unit.nil?, 'Disabled unit testing must omit the task')
    end
    sast = fanout['tasks'].find { |t| t['name'] == 'coverity-' + name }
    check(sast['params'].find { |p| p['name'] == 'capture-paths' }['value'] == service['paths'].join(','), 'Coverity must use each catalog service paths')
    build = fanout['tasks'].find { |t| t['name'] == 'build-' + name }
    args = build['params'].find { |p| p['name'] == 'build-args' }['value']
    check(args == [front ? 'BUILD_ENVIRONMENT=$(params.env)' : 'CERT_KEYWORD=$(params.env)'], 'env must control build arguments')
    clone = fanout['tasks'].find { |t| t['name'] == 'clone-' + name }
    check(clone['params'].find { |p| p['name'] == 'url' }['value'] == '$(params.source-url)', 'Clone must consume source-url')
  end
  check(fanout['tasks'].none? { |t| t['name'].start_with?('verify-') }, 'Verify belongs to promotion')
  direct_run = YAML.load_file("config/application-build/#{scope}-pipelinerun.yaml")
  entry_name = "application-#{scope}-build"
  entry = get.call('Pipeline', entry_name)['spec']
  check(direct_run['kind'] == 'PipelineRun' && direct_run.dig('spec', 'pipelineRef', 'name') == entry_name, 'Manual file must start the scope entry Pipeline')
  check(direct_run['spec']['params'].map { |p| p['name'] } == ['services'], 'Manual PipelineRun must supply only the service list')
  check(direct_run['spec'].fetch('workspaces', []).empty? && entry.fetch('workspaces', []).empty?, 'UI start must require no workspace inputs')
  entry_defaults = entry['params'].to_h { |p| [p['name'], p['default']] }
  check(direct_run['spec']['params'][0]['value'] == entry_defaults['services'], 'Manual service list must match its console default')
  %w[services source-url source-revision env source-commit image-tag].each { |p| check(entry_defaults[p] == defaults[p], 'Console defaults must match fanout defaults') }
  check(entry_defaults['image-tag'] == '', 'Manual image tag must default to automatic SHA tagging')
  check(fanout['tasks'].first['params'].any? { |p| p['name'] == 'image-tag' && p['value'] == '$(params.image-tag)' }, 'Manual tag must reach resolver')
  check(updater_task['params'].any? { |p| p['name'] == 'image-tag' && p['value'] == '$(params.image-tag)' }, 'Manual tag must reach GitOps validation')
  check(entry['tasks'].size == 1 && entry['tasks'][0].dig('taskRef', 'name') == scope + '-build-dispatch', 'UI entry must use the shared dispatcher')
  check(entry['results'].any? { |r| r['name'] == 'build-pipeline-run' }, 'UI must expose the actual build run name')
  updater = tasks.fetch(scope + '-gitops-update')
  env = updater['stepTemplate']['env'].to_h { |e| [e['name'], e['value']] }
  check(env['VALUES_FILE'] == "pre-production/apps/#{scope}.yaml" && env['GITOPS_BRANCH'] == 'pre-production', 'Incorrect GitOps target')
  check(env['GITOPS_URL'].end_with?('/argocd'), 'Incorrect accessible GitOps repo')
  check(updater['steps'].find { |s| s['name'] == 'update-yaml' }['env'].any? { |e| e['name'] == 'IMAGE_TAG' && e['value'] == '$(params.image-tag)' }, 'GitOps must receive expected manual tag')
  launcher = tasks.fetch(scope + '-build-dispatch')
  factory_step = launcher['steps'].last
  check(factory_step['command'] == ['node'] && factory_step['args'] == ['/config/build-fanout-dispatch.js'] && !factory_step.key?('script'), 'Run selected-only builder from ConfigMap to preserve generated Pipeline parameter references')
  factory = get.call('ConfigMap', scope + '-dispatch-config')['data']['build-fanout-dispatch.js']
  check(factory == File.read('pipelines/chart/files/build-fanout-dispatch.js'), 'Mounted builder must match validated source')
  manual_names = config['catalog'].map { |s| s['name'] }
  check(launcher['params'].find { |p| p['name'] == 'services' }['default'] == manual_names.join(','), 'Manual chart default must list every enabled service')
  check(launcher['params'].find { |p| p['name'] == 'source-url' }['default'] == defaults['source-url'], 'Launcher source-url default drift')
  check(launcher['params'].find { |p| p['name'] == 'env' }['default'] == defaults['env'], 'Launcher env default drift')
  check(launcher['params'].find { |p| p['name'] == 'image-tag' }['default'] == '', 'Dispatcher manual tag default drift')
  check(launcher['steps'].last['env'].any? { |e| e['name'] == 'IMAGE_TAG' && e['value'] == '$(params.image-tag)' }, 'Dispatcher must pass manual tag into selected graph')
  check(launcher['workspaces'].find { |w| w['name'] == 'git-credentials' }['optional'], 'Dispatcher credentials must be optional workspace input')
  check(launcher['volumes'].any? { |v| v.dig('secret', 'secretName') == 'git-credentials' }, 'Dispatcher must mount configured credentials internally')
  run = runs.find { |r| r.dig('spec', 'taskRef', 'name') == scope + '-build-dispatch' }
  check(run && run['kind'] == 'TaskRun' && run['spec']['serviceAccountName'] == scope + '-dispatcher', 'Incorrect launcher example')
  check(run['spec']['params'].find { |p| p['name'] == 'services' }['value'].split(',') == manual_names, 'Manual example must list every enabled service')
  check(run['spec']['params'].find { |p| p['name'] == 'source-url' }['value'] == defaults['source-url'], 'Manual source-url drift')
  check(run['spec']['params'].find { |p| p['name'] == 'env' }['value'] == 'dev', 'Manual env must default dev')
  check(run['spec']['workspaces'].none? { |w| w['volumeClaimTemplate'] }, 'Launcher must allocate no PVC')
  run['spec']['params'].each { |p| check(launcher['params'].any? { |v| v['name'] == p['name'] }, 'Unknown sample run parameter') }
  listener = get.call('EventListener', scope + '-pr')
  check(listener.to_json.include?('lastMergeTargetCommit') && listener.to_json.include?('compareSecret'), 'PR diff inputs and requested auth mode')
  listener_role = get.call('Role', scope + '-pr-listener')
  check(listener_role['rules'].any? { |r| r['resources'] == ['secrets'] && r['verbs'] == ['get'] && r['resourceNames'] == [scope + '-pr-webhook-auth'] }, 'Webhook listener needs scoped authentication Secret access')
  check(get.call('Route', scope + '-pr-webhook').dig('spec', 'tls', 'insecureEdgeTerminationPolicy') == 'Redirect', 'Webhook credentials require HTTPS')
  template = get.call('TriggerTemplate', scope + '-azure-pr')
  triggered = template['spec']['resourcetemplates'][0]['spec']
  check(template['spec']['resourcetemplates'][0]['kind'] == 'PipelineRun' && triggered['pipelineRef']['name'] == entry_name, 'PR must use same UI entry Pipeline as manual')
  check(triggered['params'].find { |p| p['name'] == 'selection-mode' }['value'] == 'diff', 'PR must select from diff')
  check(triggered['params'].find { |p| p['name'] == 'source-url' }['value'] == defaults['source-url'], 'PR source-url default drift')
  check(triggered['params'].find { |p| p['name'] == 'env' }['value'] == 'dev', 'PR env default drift')
  check(triggered.fetch('workspaces', []).empty?, 'PR entry must use internally managed credentials, matching console/CLI')
  supplied = triggered['params'].to_h { |p| [p['name'], p['value']] }
  check((supplied.keys - entry_defaults.keys).empty?, 'PR supplied unknown entry parameters')
  check(!supplied.key?('image-tag') && entry_defaults['image-tag'] == '', 'PR must retain automatic commit tags')
  binding = get.call('TriggerBinding', scope + '-azure-pr')['spec']['params'].to_h { |p| [p['name'], p['value']] }
  check(binding['source-revision'] == '$(body.resource.sourceRefName)' &&
        binding['source-commit'] == '$(body.resource.lastMergeSourceCommit.commitId)' &&
        binding['target-commit'] == '$(body.resource.lastMergeTargetCommit.commitId)', 'Azure PR SHA/branch mapping drift')
  filter = listener.dig('spec', 'triggers', 0, 'interceptors', 0, 'params').find { |p| p['name'] == 'filter' }['value']
  check(filter.include?("body.resource.repository.remoteUrl == '#{defaults['source-url']}'") &&
        filter.include?("body.resource.targetRefName == 'refs/heads/preprod'") &&
        filter.include?("body.resource.status == 'active'") &&
        %w[git.pullrequest.created git.pullrequest.updated].all? { |event| filter.include?(event) }, 'Azure PR filters drift')
  # Resolve real-shaped Azure fields through the rendered binding/template.
  # This checks data wiring, not execution of the CEL interceptor or cluster API.
  %w[git.pullrequest.created git.pullrequest.updated].each do |event|
    body = {'eventType' => event, 'resource' => {'status' => 'active', 'pullRequestId' => 123,
      'sourceRefName' => 'refs/heads/feature/pr-test', 'targetRefName' => "refs/heads/preprod",
      'repository' => {'remoteUrl' => defaults['source-url']},
      'lastMergeSourceCommit' => {'commitId' => 'a' * 40}, 'lastMergeTargetCommit' => {'commitId' => 'b' * 40}}}
    context = {'body' => body, 'extensions' => {'pr-id' => '123', 'source-short' => 'a' * 12, 'target-short' => 'b' * 12}}
    resolved = binding.transform_values do |value|
      path = value.match(/\A\$\(([^)]+)\)\z/)[1].split('.')
      context.dig(*path) || raise('Unresolved Azure binding')
    end
    rendered_run = JSON.parse(JSON.generate(template['spec']['resourcetemplates'][0]).gsub(/\$\(tt\.params\.([^)]+)\)/) { resolved.fetch(Regexp.last_match(1)) })
    inputs = rendered_run['spec']['params'].to_h { |p| [p['name'], p['value']] }
    check(inputs['source-revision'] == 'refs/heads/feature/pr-test' && inputs['source-commit'] == 'a' * 40 && inputs['target-commit'] == 'b' * 40, 'PR payload did not reach launcher inputs')
    check(rendered_run['metadata']['name'] == "#{scope}-pr-123-#{'a' * 12}-#{'b' * 12}", 'PR run identity must include both commits')
  end
  route = get.call('Route', scope + '-pr-webhook')['spec']
  check(route['to']['name'] == 'el-' + scope + '-pr' && route['tls']['termination'] == 'edge', 'Route must reach correct listener')
  role = get.call('Role', scope + '-dispatcher')['rules']
  check(role.any? { |r| r['resources'] == ['pipelineruns'] && r['verbs'].sort == %w[create get] }, 'Launcher must have only get/create run permissions')
  binding = get.call('RoleBinding', scope + '-dispatcher')
  check(binding['subjects'].any? { |s| s['kind'] == 'ServiceAccount' && s['name'] == 'pipeline' && s['namespace'] == 'devops' }, 'Console pipeline account needs launch permissions')
end
check(documents.none? { |d| d.dig('metadata', 'name') == 'frontend-pr-webhook-proxy' }, 'Legacy proxy must not shadow dispatcher route')
Dir.mktmpdir do |tmp|
  tasks.each do |name, spec|
    spec.fetch('steps', []).each_with_index do |step, i|
      next unless step.fetch('script', '').match?(/\A#!.*(?:sh|bash)/)
      file = File.join(tmp, "#{name}-#{i}.sh")
      File.write(file, step['script'])
      _, err, result = Open3.capture3('bash', '-n', file)
      check(result.success?, err)
    end
  end
  # A pinned commit exercises the real resolver without contacting a Git server.
  credentials = File.join(tmp, 'credentials')
  Dir.mkdir(credentials)
  resolver = tasks.fetch('backend-build-resolve')['steps'][0]['script']
  commit_file = File.join(tmp, 'commit')
  tag_file = File.join(tmp, 'tag')
  resolver = resolver.gsub('$(workspaces.git-credentials.path)', credentials)
                     .gsub('$(results.commit.path)', commit_file)
                     .gsub('$(results.tag.path)', tag_file)
  script = File.join(tmp, 'resolver.sh')
  File.write(script, resolver)
  source_sha = '12345678' + 'a' * 32
  environment = {'HOME' => File.join(tmp, 'git-home'), 'SOURCE_URL' => 'https://git.example/team/backend',
                 'BUILD_ENV' => 'dev', 'REVISION' => 'test', 'COMMIT' => source_sha,
                 'SERVICES' => 'acl-service,core-service', 'EXPECTED_SERVICES' => 'acl-service,core-service'}
  _, err, result = Open3.capture3(environment, 'sh', script)
  check(result.success? && File.read(commit_file) == source_sha && File.read(tag_file) == '12345678', err)
  ['pre-test-20261028-01', 'v1.2.3-rc.1', '_test', 'a' * 128].each do |tag|
    _, err, result = Open3.capture3(environment.merge('IMAGE_TAG' => tag), 'sh', script)
    check(result.success? && File.read(tag_file) == tag && File.read(commit_file) == source_sha, err)
  end
  ['-bad', '.bad', 'bad/tag', 'bad tag', "good\n", 'a' * 129, '$(id)'].each do |tag|
    _, _, result = Open3.capture3(environment.merge('IMAGE_TAG' => tag), 'sh', script)
    check(!result.success?, 'Invalid manual image tag must fail before building')
  end
  [{'BUILD_ENV' => 'dev$(id)'}, {'SOURCE_URL' => 'https://user:password@git.example/backend'},
   {'SERVICES' => 'acl-service'}].each do |invalid|
    _, _, result = Open3.capture3(environment.merge(invalid), 'sh', script)
    check(!result.success?, 'Unsafe input or changed graph selection must fail before building')
  end
  # The console entry supplies no workspace: credentials must use the internal mount.
  launch_work = File.join(tmp, 'launch-work')
  Dir.mkdir(launch_work)
  source_step = tasks.fetch('backend-build-dispatch')['steps'][0]['script']
  source_step = source_step.gsub('/credentials/git', credentials).gsub('/work', launch_work)
  launch_script = File.join(tmp, 'launch-source.sh')
  File.write(launch_script, source_step)
  _, err, result = Open3.capture3(environment.merge('HOME' => File.join(tmp, 'launch-home'),
    'CREDENTIALS_PATH' => '', 'MODE' => 'manual', 'TARGET_COMMIT' => ''), 'sh', launch_script)
  check(result.success? && File.read(File.join(launch_work, 'commit')) == source_sha, err)
end
enabled_output, enabled_error, enabled_status = Open3.capture3(*command, '--set', 'frontendRelease.testsEnabled=true', '--set', 'backendBuild.testsEnabled=true')
check(enabled_status.success?, enabled_error)
enabled_documents = YAML.load_stream(enabled_output).compact
%w[backend frontend].each do |scope|
  enabled_spec = enabled_documents.find { |d| d['kind'] == 'Pipeline' && d.dig('metadata', 'name') == "application-#{scope}-build-fanout" }['spec']
  units = enabled_spec['tasks'].select { |t| t['name'].start_with?('test-') }
  check(units.size == (scope == 'frontend' ? 3 : 17), 'Every selected service test must be restorable')
  units.each do |unit|
    expected = 'unit-test-dmz'
    check(unit['taskRef']['name'] == expected, 'Restored tests must use the existing scope Task')
    check(!unit.key?('onError'), 'Unit test failures must block both scopes')
    build = enabled_spec['tasks'].find { |t| t['name'] == unit['name'].sub(/^test-/, 'build-') }
    sast = enabled_spec['tasks'].find { |t| t['name'] == unit['name'].sub(/^test-/, 'coverity-') }
    check(build['runAfter'] == [sast ? sast['name'] : unit['name']], 'Restored tests must precede build')
    check(sast['runAfter'] == [unit['name']], 'SAST must follow restored tests') if sast
  end
end
[['frontendRelease.selectedServices', '["wrong-portal"]'], ['frontendRelease.selectedServices', '["admin-portal","admin-portal"]'], ['frontendRelease.dispatch.maxParallel', '0']].each do |key, value|
  _, _, result = Open3.capture3(*command, '--set-json', key + '=' + value)
  check(!result.success?, 'Invalid frontend dispatcher settings must fail rendering')
end
puts 'Passed single-values selected-only fanout templates, working stages, GitOps, CSV launcher, PR routing, RBAC and shell checks'

# Each selected service uploads to its own configured stream; unconfigured lanes
# are allowed in the installed catalog and fail at runtime only if selected.
stream_output, stream_error, stream_status = Open3.capture3(*command,
  '--set', 'coverity.upload.enabled=true',
  '--set-string', 'coverity.streams.backend.acl-service=ACL-STREAM',
  '--set-string', 'coverity.streams.backend.core-service=CORE-STREAM',
  '--set-string', 'coverity.streams.frontend.admin-portal=ADMIN-STREAM',
  '--set-string', 'coverity.streams.frontend.applicant-portal=APPLICANT-STREAM')
check(stream_status.success?, stream_error)
stream_docs = YAML.load_stream(stream_output).compact
{'backend' => {'acl-service' => 'ACL-STREAM', 'core-service' => 'CORE-STREAM'},
 'frontend' => {'admin-portal' => 'ADMIN-STREAM', 'applicant-portal' => 'APPLICANT-STREAM'}}.each do |scope, mappings|
  spec = stream_docs.find { |d| d['kind'] == 'Pipeline' && d.dig('metadata', 'name') == "application-#{scope}-build-fanout" }['spec']
  mappings.each do |name, stream|
    task = spec['tasks'].find { |t| t['name'] == 'coverity-' + name }
    check(task['params'].find { |p| p['name'] == 'stream' }['value'] == stream, 'Service stream routing mismatch')
  end
end
_, _, old_stream_status = Open3.capture3(*command, '--set', 'coverity.streams.backend=old-scope-stream')
check(!old_stream_status.success?, 'Scope-wide stream configuration must be rejected')
puts 'Passed catalog-based Coverity paths and independent service stream mappings'

cleanup = get.call('CronJob', 'application-build-pvc-cleanup')['spec']
check(cleanup['suspend'] != true && cleanup['schedule'] == '0 3 * * 5' && cleanup['timeZone'] == 'Asia/Riyadh', 'Cleanup CronJob must be active on its agreed schedule')
cleaner = cleanup.dig('jobTemplate', 'spec', 'template', 'spec')
check(cleaner['serviceAccountName'] == 'application-build-pvc-cleanup', 'Cleanup must use its dedicated identity')
check(cleaner['containers'][0]['env'].find { |e| e['name'] == 'DRY_RUN' }['value'] == 'false', 'Cleanup must perform eligible deletions')
puts 'Passed active cleanup schedule, identity and deletion mode'
