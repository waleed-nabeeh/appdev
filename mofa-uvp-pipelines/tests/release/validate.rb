#!/usr/bin/env ruby
require 'yaml'
require 'json'
require 'open3'
require 'tmpdir'
Dir.chdir(File.expand_path('../..', __dir__))
def check(ok, message)
  raise message unless ok
end
def render(enabled)
  output, error, status = Open3.capture3('helm', 'template', 'release-pipeline', './pipelines/chart', '-n', 'devops',
    '-f', 'config/application-build/values.yaml', '--set', 'releaseLifecycle.triggers.credentials.create=false', '--set', 'releasePreparation.runSelectedPipelines=false', '--set', "releasePreparation.enabled=#{enabled}", "--set", "releaseCandidate.enabled=false", "--set", "releaseLifecycle.enabled=false")
  check(status.success?, error)
  YAML.load_stream(output).compact.to_h { |d| [[d['kind'], d['metadata']['name']], d] }
end
before = render(false)
after = render(true)
before.each { |key, value| check(after[key] == value, "Changed existing resource #{key}") }
check(after.keys - before.keys == [['ConfigMap', 'release-prepare-config'], ['Pipeline', 'application-release-prepare']], 'Unexpected release resources/RBAC')
spec = after.fetch(['Pipeline', 'application-release-prepare'])['spec']
check(spec['params'].map { |p| p['name'] } == ['target-environment','source-release-version','base-version','release-type','production-release-version','backend-hotfix-branch','frontend-hotfix-branch'], 'Prepare must capture version and target environment')
check(!spec.key?('workspaces'), 'Preparation must not need manual PVC/Secret inputs')
task = spec['tasks'].fetch(0)
check(task['retries'] == 2 && task['taskSpec']['results'].map { |r| r['name'] }.sort == spec['results'].map { |r| r['name'] }.sort, 'Retry/result mismatch')
step = task['taskSpec']['steps'].fetch(0)
check(step['env'].any? { |e| e['name'] == 'RUN_ID' && e['value'] == '$(context.pipelineRun.uid)' }, 'Reservation must use stable run UID')
check(task['taskSpec']['volumes'].find { |v| v['name'] == 'git-credentials' }['secret']['secretName'] == 'git-credentials', 'Must reuse Git Secret')
cm = after.fetch(['ConfigMap', 'release-prepare-config'])['data']
config = YAML.safe_load(cm['config.yaml'])
check(config['revision'] == 'ocp' && config.dig('threeScale', 'branch') == 'preprod', 'Wrong trial branches')
check(YAML.safe_load(cm['release-inputs.yaml']) == YAML.safe_load(File.read('config/release/seed/release-inputs.yaml')), 'Seed inputs drifted')
Dir.mktmpdir('release-script') do |dir|
  path = File.join(dir, 'prepare.sh')
  File.write(path, step['script'])
  check(system('bash', '-n', path), 'Invalid preparation shell')
end
puts 'PASS: opt-in release preparation, existing-resource parity, single input, results, Secret reuse and shell syntax'

def candidate_render(enabled)
  output, error, status = Open3.capture3('helm', 'template', 'release-pipeline', './pipelines/chart', '-n', 'devops',
    '-f', 'config/application-build/values.yaml', '--set', 'releaseLifecycle.triggers.credentials.create=false', '--set', 'releasePreparation.runSelectedPipelines=false', '--set', "releaseCandidate.enabled=#{enabled}")
  check(status.success?, error)
  YAML.load_stream(output).compact.to_h { |d| [[d['kind'], d['metadata']['name']], d] }
end
candidate_before = candidate_render(false)
candidate_after = candidate_render(true)
candidate_before.each { |key, value| check(candidate_after[key] == value, "Candidate altered existing resource #{key}") }
check((candidate_after.keys - candidate_before.keys).sort == [
  ['Role', 'release-candidate'], ['RoleBinding', 'release-candidate'],
  ['Pipeline', 'application-release-candidate'], ['Pipeline', 'application-release-candidate-workflow'], ['Pipeline','application-release-resume']].sort, 'Unexpected coordinator resources')
entry = candidate_after.fetch(['Pipeline', 'application-release-candidate'])['spec']
worker = candidate_after.fetch(['Pipeline', 'application-release-candidate-workflow'])['spec']
check(entry['params'].map { |p| p['name'] } == ['base-version'] && !entry.key?('workspaces'), 'Coordinator must require only product version')
check(worker['tasks'][0]['retries'] == 1, 'Coordinator retry changed')
role = candidate_after.fetch(['Role', 'release-candidate'])['rules']
check(role == [{'apiGroups'=>['tekton.dev'],'resources'=>['pipelineruns'],'verbs'=>['get','create']},
               {'apiGroups'=>['tekton.dev'],'resources'=>['taskruns'],'verbs'=>['get']},
               {'apiGroups'=>[''],'resources'=>['configmaps'],'verbs'=>['get','create']}], 'Coordinator RBAC must only read TaskRuns and never patch/delete resources')
config = YAML.safe_load(candidate_after.fetch(['ConfigMap', 'release-prepare-config'])['data']['config.yaml'])
%w[backend frontend].each do |scope|
  check(config.dig('applications', scope, 'sourceRevision') == 'preprod', 'Combined trial must preserve current application sources')
  check(config.dig('applications', scope, 'gitops', 'branch') == 'pre-production', 'Combined trial must preserve application GitOps branch')
end
check(config.dig('threeScale', 'branch') == 'preprod' && config.dig('threeScale', 'sourceRevision') == 'dev', 'Wrong 3scale trial mapping')
puts 'PASS: combined coordinator opt-in parity, single input, bounded RBAC and existing branch mappings'

lifecycle_docs = lambda do |enabled|
  output, error, status = Open3.capture3('helm', 'template', 'release-pipeline', './pipelines/chart', '-n', 'devops',
    '-f', 'config/application-build/values.yaml', '--set', 'releaseLifecycle.triggers.credentials.create=false', '--set', 'releasePreparation.runSelectedPipelines=false', '--set', 'releaseLifecycle.triggers.enabled=false', '--set', "releaseLifecycle.enabled=#{enabled}")
  check(status.success?, error)
  YAML.load_stream(output).compact.to_h { |d| [[d['kind'], d['metadata']['name']], d] }
end
old = lifecycle_docs.call(false)
current = lifecycle_docs.call(true)
old.each { |key, value| check([['Pipeline', 'application-release-prepare'],['Pipeline','application-3scale-run']].include?(key) || current[key] == value, "Approval flow changed unrelated resource #{key}") }
check((current.keys - old.keys).sort == [['Role','release-run'],['RoleBinding','release-run'],
      ['Pipeline','application-release-run-workflow'],['Pipeline','application-release-run']].sort, 'Unexpected approval execution resources')
execute = current.fetch(['Pipeline','application-release-run'])['spec']
check(execute['params'].map { |p| p['name'] } == ['release-version'] && !execute.key?('workspaces'), 'Manual recovery must ask only for release version')
plan_step = current.fetch(['Pipeline','application-release-prepare'])['spec']['tasks'][0]['taskSpec']['steps'][0]
check(plan_step['script'].include?('/configuration/release_lifecycle.py'), 'Prepare must plan rather than build before approval')
execution_role = current.fetch(['Role','release-run'])['rules']
check(execution_role == [{'apiGroups'=>['tekton.dev'],'resources'=>['pipelineruns'],'verbs'=>['get','create']},
      {'apiGroups'=>['tekton.dev'],'resources'=>['taskruns'],'verbs'=>['get']}], 'Execution role must not mutate runs or cluster resources')
config = YAML.safe_load(current.fetch(['ConfigMap','release-prepare-config'])['data']['config.yaml'])
check(config.dig('foundationVersioning','revision') == 'master', 'Keep existing versioning master branch')
puts 'PASS: approval-first preparation, PR-only execution input, narrow RBAC and preserved master branch'

output, error, status = Open3.capture3('helm', 'template', 'release-pipeline', './pipelines/chart', '-n', 'devops',
  '-f', 'config/application-build/values.yaml', '--set', 'releaseLifecycle.triggers.credentials.create=false')
check(status.success?, error)
combined = YAML.load_stream(output).compact.to_h { |d| [[d['kind'], d['metadata']['name']], d] }
input_spec = combined.fetch(['Pipeline','application-release-prepare'])['spec']
check(input_spec['params'].map { |p| p['name'] } == ['target-environment','source-release-version','base-version','release-type','production-release-version','backend-hotfix-branch','frontend-hotfix-branch'] && !input_spec.key?('workspaces'), 'Prepare must take version and approved target')
check(input_spec['results'].map { |r| r['name'] }.include?('pull-request-url'), 'Prepare must return an approval PR')
input_step = input_spec['tasks'][0]['taskSpec']['steps'][0]
check(input_step['env'].include?({'name'=>'RELEASE_STAGE','value'=>'plan'}) && input_step['script'].include?('/configuration/release_lifecycle.py'), 'Prepare must plan a versioned approval PR')
run_spec = combined.fetch(['Pipeline','application-release-run'])['spec']
check(run_spec['params'].map { |p| p['name'] } == ['release-version'] && !run_spec.key?('workspaces'), 'Run must take only the release version')
seed = YAML.safe_load(File.read('config/release/seed/release-inputs.yaml'))
check(seed.dig('components','backend') == {'enabled'=>true,'services'=>['acl-service']} &&
      seed.dig('components','frontend') == {'enabled'=>true,'services'=>['admin-portal']} &&
      seed.dig('components','foundation') == {'enabled'=>true,'components'=>['3scale']}, 'Wrong three-component trial selection')
puts 'PASS: Prepare creates an approval plan and Run accepts only release-version'
config = YAML.safe_load(combined.fetch(['ConfigMap','release-prepare-config'])['data']['config.yaml'])
check(config['seedTestInputs'] == false, 'Preserve existing ocp selections')
puts 'PASS: existing ocp selections remain authoritative'

listener = combined.fetch(['EventListener','release-merge'])
filter = listener.dig('spec','triggers',0,'interceptors',0,'params').find { |p| p['name'] == 'filter' }['value']
["compareSecret('authorization', 'backend-pr-webhook-auth')", "body.eventType == 'git.pullrequest.updated'",
 "body.resource.status == 'completed'", "body.resource.mergeStatus == 'succeeded'",
 "body.resource.targetRefName == 'refs/heads/ocp'", "body.resource.repository.remoteUrl == '" + config['repository'] + "'",
 'refs/heads/release/proposals/', 'lastMergeCommit.commitId.matches', 'forkSource == null'].each do |guard|
  check(filter.include?(guard), "Missing merge trigger guard: #{guard}")
end
tt = combined.fetch(['TriggerTemplate','release-merge'])
run = tt.dig('spec','resourcetemplates',0)
check(run.dig('spec','pipelineRef','name') == 'application-release-run-workflow', 'Webhook must use the approval-verifying worker')
check(run.dig('spec','params') == [{'name'=>'pr-id','value'=>'$(tt.params.pr-id)'},
                                 {'name'=>'merge-commit','value'=>'$(tt.params.merge-commit)'}], 'Webhook must pin PR and merge identity')
check(run.dig('spec','timeouts','pipeline') == '5h0m0s', 'Webhook timeout must cover actual builds')
name = run.dig('metadata','name').gsub('$(tt.params.pr-id)', '1234567890').gsub('$(tt.params.merge-commit)', 'a'*40)
check(name.length <= 63 && !run['metadata'].key?('generateName'), 'Webhook run identity must be deterministic and bounded')
role = combined.fetch(['Role','release-merge-listener'])['rules']
check(role == [{'apiGroups'=>['tekton.dev'],'resources'=>['pipelineruns'],'verbs'=>['create']},
              {'apiGroups'=>[''],'resources'=>['secrets'],'resourceNames'=>['backend-pr-webhook-auth'],'verbs'=>['get']}], 'Merge listener must have bounded permissions')
route = combined.fetch(['Route','release-merge-webhook'])['spec']
check(route.dig('tls','termination') == 'edge' && route.dig('tls','insecureEdgeTerminationPolicy') == 'Redirect' &&
      route.dig('to','name') == 'el-release-merge', 'Merge webhook must use HTTPS and the intended listener')
release_names = combined.values.select { |d| d['kind'] == 'Pipeline' && d.dig('metadata','name').start_with?('application-release-') }.map { |d| d['metadata']['name'] }.sort
check(release_names == %w[application-release-prepare application-release-run application-release-run-workflow], 'Remove obsolete release entries from active installation')
output, error, status = Open3.capture3('helm', 'template', 'release-pipeline', './pipelines/chart', '-n', 'devops',
  '-f', 'config/application-build/values.yaml', '--set', 'releaseLifecycle.triggers.credentials.create=false', '--set', 'releaseLifecycle.triggers.enabled=false')
check(status.success?, error)
without_hook = YAML.load_stream(output).compact.to_h { |d| [[d['kind'],d['metadata']['name']],d] }
without_hook.each { |key,value| check(combined[key] == value, "Webhook changed an existing resource: #{key}") }
check((combined.keys - without_hook.keys).length == 9, 'Webhook must add only listener/bindings/RBAC/route resources')
puts 'PASS: authenticated merge trigger, exact PR/commit binding, deterministic run name, HTTPS, scoped RBAC and release cleanup'

prepare_step = combined.fetch(['Pipeline','application-release-prepare']).dig('spec','tasks',0,'taskSpec','steps',0)
check(!prepare_step['script'].include?('release_webhook.py'), 'Prepare must not register Azure webhooks')
check(!combined.key?(['Role','release-webhook-setup']) && !combined.key?(['RoleBinding','release-webhook-setup']), 'Remove setup-only permissions')
check(!combined.fetch(['ConfigMap','release-prepare-config'])['data'].key?('release_webhook.py'), 'Remove setup helper from mounted configuration')
puts 'PASS: Azure webhook registration removed; merge listener and credential support retained'

check(input_spec['params'].find { |p| p['name']=='target-environment' }['default']=='preprod', 'Keep current preprod mapping')
check(input_step['env'].include?({'name'=>'TARGET_ENVIRONMENT','value'=>'$(params.target-environment)'}), 'Environment must reach planner')
puts 'PASS: target-environment input defaults to preprod and reaches approval planning'

check(input_step['env'].include?({'name'=>'SOURCE_RELEASE_VERSION','value'=>'$(params.source-release-version)'}), 'Completed preprod RC must reach PROD planner')
check(config.dig('promotion','enabled') == true, 'Existing application promotion must be wired into release config')
%w[backend frontend].each do |scope|
  check(config.dig('promotion','applications',scope,'branch') == 'production', 'PROD must preserve existing target branch')
  check(config.dig('promotion','applications',scope,'file') == "production/apps/#{scope}.yaml", 'PROD must preserve existing values file')
end
check(combined.fetch(['ConfigMap','release-prepare-config'])['data'].key?('release_promotion.py'), 'PROD worker code must be mounted')
puts 'PASS: same Prepare captures source RC and reuses existing production targets'

check(!File.read('pipelines/chart/templates/release-prepare.yaml').include?('initializeInputs'), 'Prepare initialization path must be removed')
check(!File.read('pipelines/chart/values.yaml').include?('initializeInputs'), 'Remove initialization flag from chart values')
