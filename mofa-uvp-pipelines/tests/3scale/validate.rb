#!/usr/bin/env ruby
require 'yaml'
require 'json'
require 'open3'
require 'tmpdir'
Dir.chdir(File.expand_path('../..', __dir__))
def check(ok, message)
  raise message unless ok
end
def render(*flags)
  out, err, status = Open3.capture3('helm', 'template', 'release-pipeline', 'pipelines/chart', '-n', 'devops',
                                 '-f', 'config/application-build/values.yaml', '--set', 'releaseLifecycle.triggers.credentials.create=false', *flags)
  check(status.success?, err)
  YAML.load_stream(out).compact
end
baseline = render('--set', 'threeScaleCi.enabled=false', '--set', 'releasePreparation.enabled=false').to_h { |d| [[d['kind'], d['metadata']['name']], d] }
enabled = render('--set', 'threeScaleCi.enabled=true', '--set', 'threeScaleCi.toolsImage=example.invalid/tools:test')
index = enabled.to_h { |d| [[d['kind'], d['metadata']['name']], d] }
baseline.each { |key, resource| check(index[key] == resource, "Existing resource changed: #{key}") }
check(!baseline.key?(['Pipeline', 'application-3scale-ci']), '3scale must be opt-in')
check(!baseline.key?(['Pipeline', 'application-3scale-run']), '3scale launcher must be opt-in')
launcher = index.fetch(['Pipeline', 'application-3scale-run'])['spec']
check(launcher['params'].map { |p| p['name'] } == %w[environment source-revision], 'Standalone launcher must ask only for environment and source branch')
check(!launcher.key?('workspaces'), 'Launcher must not require manual workspace bindings')
check(index.fetch(['Role', 'threescale-launcher'])['rules'] ==
      [{'apiGroups' => ['tekton.dev'], 'resources' => ['pipelineruns'], 'verbs' => ['create']}], 'Overbroad launcher role')
binding = index.fetch(['RoleBinding', 'threescale-launcher'])
check(binding['subjects'] == [{'kind' => 'ServiceAccount', 'name' => 'pipeline', 'namespace' => 'devops'}], 'Wrong launcher identity')
spec = index.fetch(['Pipeline', 'application-3scale-ci'])['spec']
tasks = spec['tasks'].to_h { |task| [task['name'], task] }
check(tasks.keys == %w[resolve-environment clone-source validate-source publish-chart record-chart update-gitops record-configuration argocd-sync], 'Wrong 3scale task order')
tasks.keys.each_cons(2) { |a, b| check(tasks[b]['runAfter'] == [a], 'Broken stage dependency') }
defaults = spec['params'].to_h { |p| [p['name'], p['default']] }
check(defaults['mode'] == 'publish' && defaults['sync-argocd'] == 'false', 'Run must default to full publication without Argo sync')
check(defaults['source-revision'] == '', 'Wrong source branch')
definitions = tasks.transform_values { |task| task['taskSpec'] || index.fetch(['Task', task['taskRef']['name']])['spec'] }
%w[validate-source update-gitops].each do |stage|
  script = definitions.fetch(stage).fetch('steps').first.fetch('script')
  check(script.include?('cp -R "$(workspaces.git-credentials.path)"/. "$HOME"/') &&
        script.include?('chmod -R go-rwx "$HOME"') &&
        script.include?('git config --global credential.helper store'),
        '3scale must initialize Git credentials like the application build pipelines')
end
tasks.each do |name, task|
  definition = definitions[name]
  inputs = task.fetch('params', []).map { |p| p['name'] }
  check((inputs - definition.fetch('params', []).map { |p| p['name'] }).empty?, 'Unknown Task parameter')
  definition.fetch('params', []).reject { |p| p.key?('default') }.each do |p|
    check(inputs.include?(p['name']), 'Missing Task parameter')
  end
  definition.fetch('workspaces', []).reject { |w| w['optional'] }.each do |w|
    check(task['workspaces'].any? { |b| b['name'] == w['name'] && spec['workspaces'].any? { |p| p['name'] == b['workspace'] } }, 'Workspace missing')
  end
end
spec.to_json.scan(/\$\(tasks\.([^.]+)\.results\.([^)]+)\)/).each do |producer, result|
  check(definitions[producer].fetch('results', []).any? { |r| r['name'] == result }, 'Unknown result')
end
config = YAML.safe_load(index.fetch(['ConfigMap', 'threescale-ci-config'])['data']['config.yaml'])
%w[dev test preprod].each do |environment|
  expected = environment == 'preprod' ? 'ocp-preprod' : environment
  check(config['environments'][environment]['branch'] == expected, 'Wrong environment branch')
end
check(!config['environments'].key?('prod'), 'Trial must not publish PROD')
check(!index.key?(['Role', 'mofa-3scale-pipeline-sync']), 'Argo RBAC must be opt-in')
trial = render
trial_config = YAML.safe_load(trial.find { |d| d['kind'] == 'ConfigMap' && d['metadata']['name'] == 'threescale-ci-config' }['data']['config.yaml'])
check(trial_config.dig('argocd', 'enabled') == false, 'Argo integration must be disabled in trial')
check(trial_config.dig('environments', 'preprod', 'branch') == 'ocp-preprod', 'Wrong isolated trial branch')
check(trial_config.dig('environments', 'preprod', 'valuesDirectory') == 'envs/preprod', 'Trial must retain preprod values path')
rbac = render('--set', 'threeScaleCi.enabled=true', '--set', 'threeScaleCi.toolsImage=example.invalid/tools:test',
              '--set', 'threeScaleCi.argocd.enabled=true',
              '--set', 'threeScaleCi.argocdRbac.enabled=true').find { |d| d['kind'] == 'Role' && d['metadata']['name'] == 'mofa-3scale-pipeline-sync' }
check(rbac['rules'][0]['verbs'] == %w[get patch] && rbac['rules'][0]['resourceNames'].size == 3, 'Overbroad Argo permissions')
Dir.mktmpdir('mofa-3scale-syntax') do |dir|
  definitions.each_value do |definition|
    definition.fetch('steps', []).each_with_index do |step, number|
      next unless step['script']
      path = File.join(dir, "step-#{number}.sh")
      File.write(path, step['script'])
      check(system('bash', '-n', path), 'Invalid rendered shell script')
    end
  end
end
run = YAML.safe_load(File.read('config/3scale/pipelinerun.yaml'))
check(run.dig('spec', 'pipelineRef', 'name') == 'application-3scale-ci', 'Wrong example pipeline')
check(run.dig('spec', 'params').find { |p| p['name'] == 'mode' }['value'] == 'publish', 'Example must use the complete single-run flow')
check(run.dig('spec', 'params').find { |p| p['name'] == 'source-revision' }['value'] == 'dev', 'Wrong example source branch')
puts '3scale Helm graph, existing-resource parity, parameters, workspaces, results, RBAC and shell checks passed.'

prod = index.fetch(['Pipeline','application-3scale-promotion'])['spec']
check(prod['tasks'].map { |t| t['name'] } == ['promote-3scale'], 'Use the promotion task name in the console')
check(prod.dig('tasks',0,'taskSpec','steps').map { |s| s['name'] } == ['promote-3scale'], 'Use the promotion step name in logs')
check(prod.fetch('workspaces',[]).empty?, 'PROD validation must not allocate a build PVC')
check(prod['params'].map { |p| p['name'] } == %w[source-release-version release-version execution-id], 'Unexpected PROD inputs')
step = prod.dig('tasks',0,'taskSpec','steps',0)
check(step['script'].include?('/configuration/release_promotion.py'), 'PROD must reuse existing promotion logic')
check(!step['script'].include?('helm push') && !step['script'].include?('oc patch'), 'PROD must not rebuild or deploy')
puts '3scale shared PROD worker and standalone launcher routing passed.'
