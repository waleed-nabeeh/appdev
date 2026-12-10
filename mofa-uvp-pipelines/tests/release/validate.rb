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
    '-f', 'config/application-build/values.yaml', '--set', "releasePreparation.enabled=#{enabled}")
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
