#!/usr/bin/env ruby
require 'open3'
root = File.expand_path('..', __dir__)
Dir.chdir(root)
checks = [
  %w[helm lint pipelines/chart -f config/application-build/values.yaml],
  %w[ruby tests/application-build/validate.rb],
  %w[ruby tests/application-build/versioning-validate.rb],
  %w[ruby tests/application-build/external-secrets-validate.rb],
  %w[ruby tests/application-build/pvc-cleanup-validate.rb],
  %w[ruby tests/promotion/validate.rb],
  %w[ruby tests/keycloak-build/validate.rb],
  %w[ruby tests/foundation-ci/validate.rb],
  %w[ruby tests/3scale/validate.rb],
  %w[ruby tests/release/validate.rb],
  [ENV.fetch('PYTHON', 'python3'), '-m', 'unittest', 'discover', '-s', 'tests/release', '-p', 'test_*.py'],
  [ENV.fetch('PYTHON', 'python3'), 'tests/3scale/test_flow.py'],
  [ENV.fetch('PYTHON', 'python3'), '-m', 'unittest', 'discover', '-s', 'tests/foundation-ci', '-p', 'test_*.py'],
]
checks.each { |cmd| abort("Failed: #{cmd.join(' ')}") unless system(*cmd) }
js = %w[tests/application-build/fanout.test.cjs tests/application-build/pr-selection.test.cjs tests/application-build/versioning.test.cjs tests/application-build/pvc-cleanup.test.cjs tests/promotion/promotion.test.cjs tests/promotion/argocd.test.cjs tests/promotion/no-initialization.test.cjs]
begin
  _, _, status = Open3.capture3('node', '--version')
  abort('Node.js is unavailable; install Node.js 24 and rerun for JavaScript checks. Ruby checks above passed.') unless status.success?
rescue Errno::ENOENT
  abort('Node.js is unavailable; install Node.js 24 and rerun for JavaScript checks. Ruby checks above passed.')
end
js.each do |file|
  code = 'Promise.resolve(require("./"+process.argv[1])).catch(error=>{console.error(error);process.exitCode=1;})'
  abort("Failed: #{file}") unless system('node', '-e', code, file)
end
puts 'All standalone validation checks passed.'
