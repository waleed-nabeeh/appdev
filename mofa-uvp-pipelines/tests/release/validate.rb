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
    '-f', 'config/application-build/values.yaml', '--set', 'releasePreparation.initializeInputs=false', '--set', 'releasePreparation.runSelectedPipelines=false', '--set', "releasePreparation.enabled=#{enabled}", "--set", "releaseCandidate.enabled=false", "--set", "releaseLifecycle.enabled=false")
  check(status.success?, error)
  YAML.load_stream(output).compact.to_h { |d| [[d['kind'], d['metadata']['name']], d] }
end
before = render(false)
after = render(true)
before.each { |key, value| check(after[key] == value, "Changed existing resource #{key}") }
check(after.keys - before.keys == [['ConfigMap', 'release-prepare-config'], ['Pipeline', 'application-release-prepare']], 'Unexpected release resources/RBAC')
spec = after.fetch(['Pipeline', 'application-release-prepare'])['spec']
check(spec['params'].map { |p| p['name'] } == ['base-version'], 'Only business version should be required')
check(!spec.key?('workspaces'), 'Preparation must not need manual PVC/Secret inputs')
task = spec['tasks'].fetch(0)
check(task['retries'] == 2 && task['taskSpec']['results'].map { |r| r['name'] }.sort == spec['results'].map { |r| r['name'] }.sort, 'Retry/result mismatch')
step = task['taskSpec']['steps'].fetch(0)
check(step['env'].any? { |e| e['name'] == 'RUN_ID' && e['value'] == '$(context.pipelineRun.uid)' }, 'Reservation must use stable run UID')
check(task['taskSpec']['volumes'].find { |v| v['name'] == 'git-credentials' }['secret']['secretName'] == 'git-credentials', 'Must reuse Git Secret')
cm = after.fetch(['ConfigMap', 'release-prepare-config'])['data']
config = YAML.safe_load(cm['config.yaml'])
check(config['revision'] == 'ocp' && config.dig('threeScale', 'branch') == 'ocp-preprod', 'Wrong trial branches')
check(YAML.safe_load(cm['release-inputs.yaml']) == YAML.safe_load(File.read('config/release/seed/release-inputs.yaml')), 'Seed inputs drifted')
Dir.mktmpdir('release-script') do |dir|
  path = File.join(dir, 'prepare.sh')
  File.write(path, step['script'])
  check(system('bash', '-n', path), 'Invalid preparation shell')
end
puts 'PASS: opt-in release preparation, existing-resource parity, single input, results, Secret reuse and shell syntax'

def candidate_render(enabled)
  output, error, status = Open3.capture3('helm', 'template', 'release-pipeline', './pipelines/chart', '-n', 'devops',
    '-f', 'config/application-build/values.yaml', '--set', 'releasePreparation.initializeInputs=false', '--set', 'releasePreparation.runSelectedPipelines=false', '--set', "releaseCandidate.enabled=#{enabled}")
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
check(config.dig('threeScale', 'branch') == 'ocp-preprod' && config.dig('threeScale', 'sourceRevision') == 'dev', 'Wrong 3scale trial mapping')
puts 'PASS: combined coordinator opt-in parity, single input, bounded RBAC and existing branch mappings'

lifecycle_docs = lambda do |enabled|
  output, error, status = Open3.capture3('helm', 'template', 'release-pipeline', './pipelines/chart', '-n', 'devops',
    '-f', 'config/application-build/values.yaml', '--set', 'releasePreparation.initializeInputs=false', '--set', 'releasePreparation.runSelectedPipelines=false', '--set', "releaseLifecycle.enabled=#{enabled}")
  check(status.success?, error)
  YAML.load_stream(output).compact.to_h { |d| [[d['kind'], d['metadata']['name']], d] }
end
old = lifecycle_docs.call(false)
current = lifecycle_docs.call(true)
old.each { |key, value| check(key == ['Pipeline', 'application-release-prepare'] || current[key] == value, "Approval flow changed unrelated resource #{key}") }
check((current.keys - old.keys).sort == [['Role','release-execute'],['RoleBinding','release-execute'],
      ['Pipeline','application-release-execute'],['Pipeline','application-release-execute-workflow'],['Pipeline','application-release-run']].sort, 'Unexpected approval execution resources')
execute = current.fetch(['Pipeline','application-release-execute'])['spec']
check(execute['params'].map { |p| p['name'] } == ['pr-id'] && !execute.key?('workspaces'), 'Execution must ask only for approval PR ID')
plan_step = current.fetch(['Pipeline','application-release-prepare'])['spec']['tasks'][0]['taskSpec']['steps'][0]
check(plan_step['script'].include?('/configuration/release_lifecycle.py'), 'Prepare must plan rather than build before approval')
execution_role = current.fetch(['Role','release-execute'])['rules']
check(execution_role == [{'apiGroups'=>['tekton.dev'],'resources'=>['pipelineruns'],'verbs'=>['get','create']},
      {'apiGroups'=>['tekton.dev'],'resources'=>['taskruns'],'verbs'=>['get']}], 'Execution role must not mutate runs or cluster resources')
config = YAML.safe_load(current.fetch(['ConfigMap','release-prepare-config'])['data']['config.yaml'])
check(config.dig('foundationVersioning','revision') == 'master', 'Keep existing versioning master branch')
puts 'PASS: approval-first preparation, PR-only execution input, narrow RBAC and preserved master branch'

output, error, status = Open3.capture3('helm', 'template', 'release-pipeline', './pipelines/chart', '-n', 'devops',
  '-f', 'config/application-build/values.yaml')
check(status.success?, error)
combined = YAML.load_stream(output).compact.to_h { |d| [[d['kind'], d['metadata']['name']], d] }
input_spec = combined.fetch(['Pipeline','application-release-prepare'])['spec']
check(input_spec['params'].map { |p| p['name'] } == ['base-version'] && !input_spec.key?('workspaces'), 'Prepare must take only base-version')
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
