#!/usr/bin/env ruby
require 'yaml'
require 'json'
require 'open3'
require 'tmpdir'
require 'fileutils'
Dir.chdir(File.expand_path('../..', __dir__))
def check(ok, message)
  raise message unless ok
end
def run(*cmd)
  out, err, status = Open3.capture3(*cmd)
  check(status.success?, "#{cmd.first}: #{err}")
  out
end
customer_values = YAML.load_file('customer-transfer/application-build/values.yaml').fetch('applicationPromotion')
check(customer_values.dig('gitops', 'revision') == 'production', 'Customer promotion branch must be explicit')
%w[backend frontend].each do |scope|
  settings = customer_values.fetch(scope)
  check(settings['sourceFile'] == "pre-production/apps/#{scope}.yaml", 'Customer preprod source must be explicit')
  %w[prod dr].each do |environment|
    check(settings[environment + 'File'] == "#{environment == 'prod' ? 'production' : 'dr'}/apps/#{scope}.yaml", 'Customer target path must be explicit')
    check(settings.fetch('initialValues').key?(environment), 'Expose first-run initial values in customer configuration')
  end
end
command = %w[helm template release-pipeline pipelines/chart -n devops -f customer-transfer/application-build/values.yaml]
temporary = YAML.load_stream(run(*command, '--set', 'applicationPromotion.prepareApplicationValues=true')).compact
%w[backend frontend].each do |scope|
  p = temporary.find { |d| d['kind']=='Pipeline' && d.dig('metadata','name')=="application-#{scope}-promotion" }
  check(p.dig('spec','tasks',0,'name')=='prepare-application-values','Temporary preparation must run first')
  check(p.dig('spec','tasks',0,'when',0,'values')==['prod'],'Preparation must not change DR')
  task = temporary.find { |d| d['kind']=='Task' && d.dig('metadata','name')=="#{scope}-promotion-prepare-application-values" }
  check(task && task.to_json.include?('sync-argocd=false'),'Preparation must require Git-only mode')
end
docs = YAML.load_stream(run(*command)).compact
%w[backend frontend].each do |scope|
  find = ->(kind, name) { docs.find { |d| d['kind'] == kind && d['metadata']['name'] == name } || raise("Missing #{kind}/#{name}") }
  pipeline = find.call('Pipeline', "application-#{scope}-promotion")['spec']
  phases = %w[validate-deployment read-release-manifest get-approved-artifacts verify-image update-gitops argocd-sync]
  definitions = phases.to_h { |phase| [phase, find.call('Task', "#{scope}-promotion-#{%w[validate-deployment argocd-sync].include?(phase) ? 'argocd' : phase}")['spec']] }
  config = JSON.parse(find.call('ConfigMap', "#{scope}-promotion-code")['data']['promotion.json'])
  check(config.dig('argo', 'namespace') == 'visa-argocd', 'Argo namespace must be filled')
  check(config.dig('argo', 'roots', 'prod') == 'production-uvisa-root-application', 'Observed PROD root must be filled')
  check(config.dig('argo', 'roots', 'dr') == 'dr-uvisa-root-application', 'DR root pattern must be filled')
  check(config['catalog'].size == (scope == 'backend' ? 17 : 3), 'Promotion catalog must match current build allowlist')
  check(config['sourceFile'] == "pre-production/apps/#{scope}.yaml", 'Wrong preprod source')
  check(config['targets'].map { |t| t['file'] } == ["production/apps/#{scope}.yaml", "dr/apps/#{scope}.yaml"], 'Wrong target files')
  check(config['targets'].map { |t| t['applicationPrefix'] } == %w[prod- dr-], 'Preparation must use distinct environment Application names')
  check(pipeline['params'].map { |p| p['name'] }.sort == %w[services sync-argocd target-environment], 'Promotion form must contain exactly three inputs')
  pipeline.to_json.scan(/\$\(params\.([^)]+)\)/).flatten.each { |name| check(pipeline['params'].any? { |p| p['name'] == name }, 'Reference to a removed public input') }
  check(pipeline['params'].find { |p| p['name'] == 'services' }['default'] == config['catalog'].map { |s| s['name'] }.join(','), 'Missing UI defaults')
  check(pipeline['params'].find { |p| p['name'] == 'sync-argocd' }['default'] == 'false', 'Customer temporary default must allow GitOps-only mode')
  check(pipeline['params'].find { |p| p['name'] == 'target-environment' }['default'] == 'prod', 'Production must be the default; DR explicitly selected')
  check(pipeline.fetch('workspaces', []).empty?, 'No manual workspace inputs for promotion')
  check(pipeline['tasks'].map { |t| t['name'] } == phases, 'Design stages must be separate graph Tasks')
  phases.each_cons(2) { |a,b| check(pipeline['tasks'].find { |t| t['name'] == b }['runAfter'] == [a], 'Verification must block later Tasks') }
  verifier = definitions.fetch('verify-image')
  check(verifier.to_json.include?('$repository@$digest') && pipeline.to_json.include?('argocd-sync'), 'Verify resolved digests and include controlled Argo sync')
  check(verifier['steps'].find { |s| s['name'] == 'verify-images' }['env'].any? { |e| e['name'] == 'HOME' && e['value'] == '/tmp/promotion-rhtas-home' }, 'Verifier needs its own writable HOME')
  check(definitions.fetch('read-release-manifest').to_json.include?('git show') && definitions.fetch('update-gitops').to_json.include?('Concurrent change'), 'Pin approved source and reject intervening file changes')
  pipeline['tasks'].each do |t|
    task = definitions.fetch(t['name'])
    check(t.dig('taskRef', 'name') == "#{scope}-promotion-#{%w[validate-deployment argocd-sync].include?(t['name']) ? 'argocd' : t['name']}", 'Wrong promotion Task')
    check(t['params'].all? { |p| task['params'].any? { |declared| declared['name'] == p['name'] } }, 'Unknown Task parameter')
    check(task['params'].reject { |p| p.key?('default') }.all? { |p| t['params'].any? { |v| v['name'] == p['name'] } }, 'Missing artifact input')
    check(task.fetch('workspaces', []).empty? && task['volumes'].none? { |v| v['persistentVolumeClaim'] }, 'Promotion must use no PVC')
    check(!t['onError'] && task['steps'].none? { |s| s['onError'] }, 'Failure must block all target updates')
    task.to_json.scan(/\$\(params\.([^)]+)\)/).flatten.each { |p| check(task['params'].any? { |v| v['name'] == p }, 'Unknown Task param reference') }
    task['steps'].each do |step|
      next unless step['script']
      Dir.mktmpdir do |tmp|
        script = File.join(tmp, 'script')
        File.write(script, step['script'])
        run('bash', '-n', script)
      end
    end
  end
  pipeline.to_json.scan(/\$\(tasks\.([^.]+)\.results\.([^)]+)\)/).each do |producer, result|
    check(definitions.fetch(producer).fetch('results').any? { |r| r['name'] == result }, 'Invalid Task result data flow')
  end
  update = definitions.fetch('update-gitops')
  check(update['steps'].map { |s| s['name'] } == %w[read-preproduction plan-promotion recheck-tags update-gitops push-production-and-dr], 'Recheck tags before writing targets')
  check(pipeline['tasks'].find { |t| t['name'] == 'update-gitops' }['params'].any? { |p| p['name'] == 'verified-digests' && p['value'] == '$(tasks.verify-image.results.digests)' }, 'Only verified artifact results may update GitOps')
end
check(docs.none? { |d| d['kind'] == 'Task' && d.dig('metadata', 'name').end_with?('-prepare-environment-values') }, 'Disabled preparation Task must not be installed')
prepared_docs = YAML.load_stream(run(*command, '--set', 'applicationPromotion.prepareEnvironmentFiles=true', '--set', 'applicationPromotion.gitops.sourceRevision=production')).compact
%w[backend frontend].each do |scope|
  pipeline = prepared_docs.find { |d| d['kind'] == 'Pipeline' && d.dig('metadata', 'name') == "application-#{scope}-promotion" }
  check(pipeline['spec']['tasks'].first['name'] == 'prepare-environment-values', 'Explicit preparation opt-in must restore the first Task')
  check(pipeline['spec']['tasks'][1]['runAfter'] == ['prepare-environment-values'], 'Preparation opt-in dependency missing')
  check(prepared_docs.any? { |d| d['kind'] == 'Task' && d.dig('metadata', 'name') == "#{scope}-promotion-prepare-environment-values" }, 'Preparation opt-in definition missing')
end
permissions = docs.select { |d| d['kind'] == 'Role' && d.dig('metadata', 'namespace') == 'visa-argocd' }
check(permissions.size == 1, 'Expected one explicit Argo namespace Role')
rule = permissions.first['rules'].first
check(rule['verbs'] == %w[get patch] && rule['resourceNames'].size == 42 && !rule['resourceNames'].include?('*'), 'Grant only 2 roots and 40 selected child names')
check(customer_values['prepareEnvironmentFiles'] == false && customer_values['prepareApplicationValues'] == false, 'Both temporary preparation modes must be disabled')
check(docs.none? { |d| d['kind'] == 'Task' && d.dig('metadata','name').end_with?('-prepare-application-values') }, 'Temporary application preparation Tasks must not be installed')
%w[production dr].each do |environment|
  root = YAML.load_file("customer-transfer/application-promotion/argocd/#{environment}-root-app.yaml")
  source = root['spec']['source']
  check(root.dig('metadata', 'namespace') == 'visa-argocd', 'Root namespace mismatch')
  check(source['path'] == environment && source['targetRevision'] == environment && source['repoURL'].end_with?('/argocd'), 'Direct GitOps root wiring mismatch')
  check(%w[apps/backend.yaml apps/frontend.yaml].all? { |f| source.dig('helm', 'valueFiles').include?(f) }, 'Both application scope files must be wired')
end
disabled = YAML.load_stream(run('helm', 'template', 'release-pipeline', 'pipelines/chart')).compact
check(disabled.none? { |d| d['metadata']['name'].include?('-promotion-read-release-manifest') }, 'New promotion must default off outside customer values')
Dir.mktmpdir do |tmp|
  FileUtils.mkdir_p(File.join(tmp, 'work'))
  FileUtils.mkdir_p(File.join(tmp, 'credentials/registry'))
  File.write(File.join(tmp, 'credentials/registry/config.json'), '{}')
  FileUtils.mkdir_p(File.join(tmp, 'bin'))
  File.write(File.join(tmp, 'bin/skopeo'), "#!/bin/sh\nprintf '%s\\n' \"$TEST_DIGEST\"\n")
  File.chmod(0755, File.join(tmp, 'bin/skopeo'))
  File.write(File.join(tmp, 'work/images.tsv'), "acl-service\tquay.example/devops/acl-service\tapproved-tag\n")
  script = File.join(tmp, 'resolve.sh')
  File.write(script, File.read('pipelines/chart/files/promotion-resolve.sh').gsub('/work', File.join(tmp, 'work')).gsub('/credentials', File.join(tmp, 'credentials')))
  env = {'PATH' => File.join(tmp, 'bin') + ':' + ENV.fetch('PATH'), 'MODE' => 'resolve', 'TEST_DIGEST' => 'sha256:' + 'a' * 64}
  _, err, status = Open3.capture3(env, 'sh', script)
  check(status.success?, err)
  _, err, status = Open3.capture3(env.merge('MODE' => 'recheck'), 'sh', script)
  check(status.success?, err)
  _, _, status = Open3.capture3(env.merge('MODE' => 'recheck', 'TEST_DIGEST' => 'sha256:' + 'b' * 64), 'sh', script)
  check(!status.success?, 'A tag changed after verification must block promotion')
  _, _, status = Open3.capture3(env.merge('TEST_DIGEST' => 'invalid'), 'sh', script)
  check(!status.success?, 'Invalid registry digest must block promotion')
end
puts 'Passed promotion Helm references, preparation-free demo graph, Argo stages and tag-race rejection'
Dir.mktmpdir do |tmp|
  remote = File.join(tmp, 'remote.git')
  seed = File.join(tmp, 'seed')
  run('git', 'init', '--bare', remote)
  run('git', 'init', '-b', 'dev', seed)
  run('git', '-C', seed, 'config', 'user.name', 'Test')
  run('git', '-C', seed, 'config', 'user.email', 'test@example.invalid')
  files = %w[backend.yaml prod-backend.yaml dr-backend.yaml frontend.yaml prod-frontend.yaml dr-frontend.yaml]
  files.each { |f| File.write(File.join(seed, f), f + '-old') }
  run('git', '-C', seed, 'add', '.')
  run('git', '-C', seed, 'commit', '-m', 'seed')
  run('git', '-C', seed, 'remote', 'add', 'origin', remote)
  run('git', '-C', seed, 'push', '-u', 'origin', 'dev')
  base = run('git', '-C', seed, 'rev-parse', 'HEAD').strip
  %w[back front stale noop].each do |name|
    run('git', 'clone', '-b', 'dev', remote, File.join(tmp, name))
  end
  push = lambda do |name, scope, target = nil|
    work = File.join(tmp, 'work-' + name)
    FileUtils.mkdir_p(work)
    FileUtils.mkdir_p(File.join(work, 'results'))
    File.write(File.join(work, 'source-commit'), base)
    target_files = target ? ["#{target}-#{scope}.yaml"] : ["prod-#{scope}.yaml", "dr-#{scope}.yaml"]
    File.write(File.join(work, 'targets.txt'), target_files.join("\n") + "\n")
    File.write(File.join(work, 'watched.txt'), (["#{scope}.yaml"] + target_files).join("\n") + "\n")
    script = File.join(work, 'push.sh')
    code = File.read('pipelines/chart/files/promotion-push.sh').gsub('/work/repo', File.join(tmp, name))
      .gsub('/work/', work + '/').gsub('/tekton/results/', File.join(work, 'results') + '/')
    File.write(script, code)
    _, err, result = Open3.capture3({'SCOPE' => scope, 'GITOPS_BRANCH' => 'dev'}, 'sh', script)
    [result.success?, err]
  end
  %w[prod-frontend.yaml dr-frontend.yaml].each { |f| File.write(File.join(tmp, 'front', f), 'frontend-new') }
  success, error = push.call('front', 'frontend')
  check(success, error)
  %w[prod-backend.yaml dr-backend.yaml].each { |f| File.write(File.join(tmp, 'back', f), 'backend-new') }
  success, error = push.call('back', 'backend')
  check(success, error)
  %w[prod-frontend.yaml dr-frontend.yaml].each { |f| check(run('git', '--git-dir', remote, 'show', 'dev:' + f) == 'frontend-new', 'Lost concurrent frontend promotion') }
  %w[prod-backend.yaml dr-backend.yaml].each { |f| check(run('git', '--git-dir', remote, 'show', 'dev:' + f) == 'backend-new', 'Both backend target files must be committed') }
  check(run('git', '--git-dir', remote, 'diff-tree', '--no-commit-id', '--name-only', '-r', 'dev').lines.map(&:strip).sort == %w[dr-backend.yaml prod-backend.yaml], 'Promotion must commit both target files together')
  %w[prod-backend.yaml dr-backend.yaml].each { |f| File.write(File.join(tmp, 'stale', f), 'stale-backend') }
  success, = push.call('stale', 'backend')
  check(!success, 'Concurrent changes to target files must fail closed')
  success, = push.call('noop', 'backend')
  check(!success, 'A stale no-change promotion must not claim current targets match')
  check(run('git', '--git-dir', remote, 'show', 'dev:backend.yaml') == 'backend.yaml-old', 'Source was modified')
  # Independent PROD and DR runs can update different files in the same scope.
  %w[prodonly dronly].each { |name| run('git', 'clone', '-b', 'dev', remote, File.join(tmp, name)) }
  File.write(File.join(tmp, 'prodonly/prod-backend.yaml'), 'production-only')
  success, error = push.call('prodonly', 'backend', 'prod')
  check(success, error)
  check(run('git', '--git-dir', remote, 'show', 'dev:dr-backend.yaml') == 'backend-new', 'PROD run changed DR')
  File.write(File.join(tmp, 'dronly/dr-backend.yaml'), 'manual-dr-only')
  success, error = push.call('dronly', 'backend', 'dr')
  check(success, error)
  check(run('git', '--git-dir', remote, 'show', 'dev:prod-backend.yaml') == 'production-only', 'DR run changed PROD')
  # Pin an older approved source while retaining the latest target definitions.
  run('git', '-C', seed, 'pull', '--ff-only', 'origin', 'dev')
  File.write(File.join(seed, 'backend.yaml'), 'newer-preproduction-source')
  run('git', '-C', seed, 'commit', '-am', 'new preproduction source')
  run('git', '-C', seed, 'push', 'origin', 'dev')
  work = File.join(tmp, 'read-work')
  credentials = File.join(tmp, 'read-credentials')
  results = File.join(tmp, 'read-results')
  [work, credentials, results].each { |d| FileUtils.mkdir_p(d) }
  definition = docs.find { |d| d['kind'] == 'Task' && d['metadata']['name'] == 'backend-promotion-read-release-manifest' }
  source_step = definition['spec']['steps'].find { |s| s['name'] == 'read-preproduction' }['script']
  source_step = source_step.gsub('/work', work).gsub('/credentials/git', credentials).gsub('/tekton/results', results)
  filename = File.join(tmp, 'read-source.sh')
  File.write(filename, source_step)
  env = {'HOME' => File.join(tmp, 'read-home'), 'GITOPS_URL' => remote, 'GITOPS_BRANCH' => 'dev', 'SOURCE_FILE' => 'backend.yaml', 'APPROVED_COMMIT' => base, 'EMIT_SOURCE_RESULTS' => 'true'}
  _, err, status = Open3.capture3(env, 'sh', filename)
  check(status.success?, err)
  check(File.read(File.join(work, 'approved-source.yaml')) == 'backend.yaml-old', 'Promotion must read the pinned source revision')
  check(File.read(File.join(work, 'repo/backend.yaml')) == 'newer-preproduction-source' && File.read(File.join(work, 'repo/prod-backend.yaml')) == 'production-only', 'Historical source must not reset current target state')
  check(File.read(File.join(results, 'source-commit')) == base && File.read(File.join(results, 'base-commit')).size == 40, 'Read Task must emit the pinned source and current base for the update Task')
  # Empty input captures the current HEAD once, including its exact source values.
  head_work = File.join(tmp, 'head-work')
  head_results = File.join(tmp, 'head-results')
  [head_work, head_results].each { |d| FileUtils.mkdir_p(d) }
  File.write(filename, source_step.gsub(work, head_work).gsub(results, head_results))
  _, error, status = Open3.capture3(env.merge('HOME' => File.join(tmp, 'head-home'), 'APPROVED_COMMIT' => ''), 'sh', filename)
  check(status.success?, error)
  captured = File.read(File.join(head_results, 'source-commit'))
  check(captured == run('git', '--git-dir', remote, 'rev-parse', 'dev').strip, 'Empty SHA must capture branch HEAD')
  check(File.read(File.join(head_work, 'approved-source.yaml')) == 'newer-preproduction-source', 'Snapshot source must match captured HEAD')
  update_work = File.join(tmp, 'update-work')
  FileUtils.mkdir_p(update_work)
  File.write(filename, source_step.gsub(work, update_work))
  _, error, status = Open3.capture3(env.merge('HOME' => File.join(tmp, 'update-home'),
    'EXPECTED_BASE' => base, 'PROD_FILE' => 'prod-backend.yaml', 'DR_FILE' => 'dr-backend.yaml'), 'sh', filename)
  check(!status.success? && error.include?('Concurrent change'), 'Fresh update Task must reject source/target changes since the read Task')
end
puts 'Passed real local Git promotion: isolated PROD/manual DR, concurrent independent targets, source pinning and stale-target rejection'
# Cross-branch source/target repositories may have independent history.
Dir.mktmpdir do |tmp|
  remote = File.join(tmp, 'remote.git')
  seed = File.join(tmp, 'seed')
  run('git', 'init', '--bare', remote)
  run('git', 'init', '-b', 'pre-production', seed)
  run('git', '-C', seed, 'config', 'user.name', 'Test')
  run('git', '-C', seed, 'config', 'user.email', 'test@example.invalid')
  FileUtils.mkdir_p(File.join(seed, 'pre-production/apps'))
  File.write(File.join(seed, 'pre-production/apps/backend.yaml'), 'approved-preprod')
  run('git', '-C', seed, 'add', '.')
  run('git', '-C', seed, 'commit', '-m', 'preprod')
  run('git', '-C', seed, 'remote', 'add', 'origin', remote)
  run('git', '-C', seed, 'push', 'origin', 'pre-production')
  source = run('git', '-C', seed, 'rev-parse', 'HEAD').strip
  run('git', '-C', seed, 'checkout', '--orphan', 'production')
  run('git', '-C', seed, 'rm', '-rf', '.')
  FileUtils.mkdir_p(File.join(seed, 'production/apps'))
  File.write(File.join(seed, 'production/apps/backend.yaml'), 'old-production')
  run('git', '-C', seed, 'add', '.')
  run('git', '-C', seed, 'commit', '-m', 'independent production')
  run('git', '-C', seed, 'push', 'origin', 'production')
  work = File.join(tmp, 'work'); results = File.join(tmp, 'results'); credentials = File.join(tmp, 'credentials')
  [work, results, credentials].each { |d| FileUtils.mkdir_p(d) }
  env = {'HOME'=>File.join(tmp,'home'), 'GITOPS_URL'=>remote, 'GITOPS_BRANCH'=>'unused',
    'GITOPS_SOURCE_BRANCH'=>'pre-production', 'GITOPS_PROD_BRANCH'=>'production', 'GITOPS_DR_BRANCH'=>'dr',
    'TARGET_ENVIRONMENT'=>'prod','SOURCE_FILE'=>'pre-production/apps/backend.yaml',
    'PROD_FILE'=>'production/apps/backend.yaml', 'DR_FILE'=>'dr/apps/backend.yaml',
    'APPROVED_COMMIT'=>'','EMIT_SOURCE_RESULTS'=>'true','SCOPE'=>'backend'}
  script = File.join(tmp, 'clone.sh')
  code = File.read('pipelines/chart/files/promotion-clone.sh').gsub('/work',work).gsub('/credentials/git',credentials).gsub('/tekton/results',results)
  File.write(script,code)
  _,error,status=Open3.capture3(env,'sh',script);check(status.success?,error)
  check(File.read(File.join(work,'approved-source.yaml'))=='approved-preprod','Read approved source from pre-production branch')
  check(!File.exist?(File.join(work,'repo/pre-production/apps/backend.yaml')),'Source checkout must not replace target branch')
  check(File.read(File.join(results,'source-commit'))==source,'Source SHA must be independent of target SHA')
  File.write(File.join(work,'repo/production/apps/backend.yaml'),'promoted-production')
  File.write(File.join(work,'targets.txt'),"production/apps/backend.yaml\n")
  File.write(File.join(work,'watched.txt'),"production/apps/backend.yaml\n")
  push_script = File.join(tmp,'push.sh')
  File.write(push_script,File.read('pipelines/chart/files/promotion-push.sh').gsub('/work/',work+'/').gsub('/tekton/results/',results+'/'))
  _,error,status=Open3.capture3(env,'sh',push_script);check(status.success?,error)
  check(run('git','--git-dir',remote,'show','production:production/apps/backend.yaml')=='promoted-production','Publish only to selected production branch')
  check(run('git','--git-dir',remote,'rev-parse','pre-production').strip==source,'Promotion must not modify preprod')
  run('git','-C',seed,'checkout','pre-production')
  File.write(File.join(seed,'pre-production/apps/backend.yaml'),'new-preprod')
  run('git','-C',seed,'commit','-am','new source');run('git','-C',seed,'push','origin','pre-production')
  _,error,status=Open3.capture3(env,'sh',push_script)
  check(!status.success? && error.include?('Preproduction values changed'),'Changed cross-branch source must block even a no-op promotion')
end
puts 'Passed cross-branch promotion with independent histories, source pinning and stale-source rejection'
