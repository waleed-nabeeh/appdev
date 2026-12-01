#!/usr/bin/env ruby
require 'yaml'
require 'json'
require 'open3'
root = File.expand_path('..', __dir__)
source = ARGV[0] && File.expand_path(ARGV[0])
abort('Usage: ruby scripts/check-parity.rb /path/to/original/appdev') unless source && File.directory?(source)
def render(root)
  values = Dir.glob(File.join(root, '*', 'application-build', 'values.yaml'))
  abort('Expected one application-build values file') unless values.length == 1
  cmd = %w[helm template release-pipeline pipelines/chart -n devops -f] + [values.first]
  out, err, status = Open3.capture3(*cmd, chdir: root)
  abort(err) unless status.success?
  YAML.load_stream(out).compact
end
def normalize(document)
  d = Marshal.load(Marshal.dump(document))
  return nil if d['kind']=='Task' && d.dig('metadata','name')=='backend-gitops-base'
  if d['kind']=='ConfigMap'
    data=d['data'] || {}
    %w[application-defaults.yaml prepare-application-values.js promotion-prepare-values.js].each { |key| data.delete(key) }
    %w[application-promotion.js application-versioning.js backend-gitops-update.js].each { |key| data[key]='reviewed-image-only-code' if data.key?(key) }
    %w[config.json promotion.json].each do |key|
      next unless data.key?(key)
      value=JSON.parse(data[key]); %w[initializeApplications environmentMappings initialValues].each { |field| value.delete(field) }
      value.dig('versioning','baseline')&.delete('allowUninitializedServices')
      data[key]=value
    end
  end
  if %w[Pipeline Task].include?(d['kind'])
    spec=d.fetch('spec')
    spec.delete('description') if d.dig('metadata','name').match?(/application-(backend|frontend)-promotion/)
    spec['params']&.reject! { |p| p['name']=='initial-values' }
    spec.dig('stepTemplate','env')&.reject! { |e| e['name']=='INITIAL_VALUES' }
    spec.fetch('tasks',[]).each { |task| task['params']&.reject! { |p| p['name']=='initial-values' } }
    if %w[backend-gitops-update frontend-gitops-update].include?(d.dig('metadata','name'))
      spec.fetch('steps',[]).each { |step| step['script']='reviewed-image-only-code' if step['name']=='update-yaml' }
    end
  end
  d
end
def index(documents)
  documents.map { |d| normalize(d) }.compact.to_h { |d| [[d['apiVersion'],d['kind'],d.dig('metadata','namespace'),d.dig('metadata','name')].join('/'),d] }
end
before, after = render(source), render(root)
old, current = index(before), index(after)
changed=(old.keys|current.keys).select { |key| old[key]!=current[key] }
abort('Unexpected resource differences: '+changed.join(', ')) unless changed.empty?
names=after.select { |d| d['kind']=='Pipeline' }.map { |d| d.dig('metadata','name') }.sort
abort('Expected eight supported Pipelines') unless names.length==8
puts JSON.pretty_generate({result:'active resource surface preserved after documented initialization removal',
  sourceResources:before.length,currentResources:after.length,pipelines:names,
  intentionalDifferences:['removed unused backend-gitops-base Task','removed application initialization controls, code and seed inputs'],
  release:'release-pipeline',namespace:'devops'})
