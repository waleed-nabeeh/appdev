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
  YAML.load_stream(out).compact.to_h do |document|
    key = [document['apiVersion'], document['kind'], document.dig('metadata','namespace'),document.dig('metadata','name')].join('/')
    [key, document]
  end
end
before, after = render(source), render(root)
abort('Rendered resources differ from the source chart') unless before == after
names = after.values.select { |d| d['kind']=='Pipeline' }.map { |d| d.dig('metadata','name') }.sort
abort('Expected eight supported Pipelines') unless names.length == 8
puts JSON.pretty_generate({result:'identical',resources:after.length,pipelines:names,release:'release-pipeline',namespace:'devops'})
