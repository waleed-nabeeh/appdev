#!/usr/bin/env ruby
require 'yaml'
require 'json'
require 'base64'
require 'open3'
require 'tmpdir'
require 'fileutils'

package = File.expand_path('../..', __dir__)
lookup = '(lookup "v1" "Secret" .Release.Namespace .Values.coverity.authSecretName)'
source = File.read(File.join(package, 'pipelines/chart/templates/coverity-auth.yaml'))
raise 'Lookup fixture must match actual template' unless source.include?(lookup)
owned = {'metadata' => {'annotations' => {'meta.helm.sh/release-name' => 'release-pipeline',
          'meta.helm.sh/release-namespace' => 'devops'}},
         'data' => {'username' => Base64.strict_encode64('fixture-user'),
                    'password' => Base64.strict_encode64('fixture$literal-password'),
                    'ca.crt' => Base64.strict_encode64('fixture-ca')}}
# Supply the lookup result as a fixture to the actual template. No live Secrets
# are read and no real credential material is passed to Helm/logs.
def render(package, source, lookup, secret, extra=[])
  Dir.mktmpdir('coverity-auth-') do |dir|
    File.write(File.join(dir, 'Chart.yaml'), "apiVersion: v2\nname: auth-test\nversion: 1.0.0\n")
    FileUtils.mkdir_p(File.join(dir, 'templates'))
    fixture = '(fromJson ' + JSON.generate(JSON.generate(secret)) + ')'
    File.write(File.join(dir, 'templates/secret.yaml'), source.sub(lookup, fixture))
    out, err, status = Open3.capture3('helm', 'template', 'release-pipeline', dir, '-n', 'devops',
      '-f', File.join(package, 'pipelines/chart/values.yaml'),
      '-f', File.join(package, 'config/application-build/values.yaml'), *extra)
    [YAML.load_stream(out).compact, err, status]
  end
end

docs, err, status = render(package, source, lookup, owned)
raise err unless status.success?
raise 'Normal upgrade must preserve installed username/password/CA' unless docs[0]['data'] == owned['data']
docs, err, status = render(package, source, lookup, owned, ['--set-string', 'coverity.credentials.password=rotated$fixture'])
raise err unless status.success?
raise 'Rotation lost username/CA' unless docs[0]['data'].reject { |k,_| k=='password' } == owned['data'].reject { |k,_| k=='password' }
raise 'Rotation did not update password' unless Base64.decode64(docs[0]['data']['password']) == 'rotated$fixture'
docs, err, status = render(package, source, lookup, owned, ['--set', 'coverity.enabled=false'])
raise 'Disabling scan must retain release-owned credentials' unless status.success? && docs[0]['data'] == owned['data']
external = {'metadata' => {'annotations' => {}}, 'data' => owned['data']}
docs, _, status = render(package, source, lookup, external)
raise 'Externally owned Secret must remain untouched' unless status.success? && docs.empty?
_, _, status = render(package, source, lookup, external, ['--set', 'coverity.credentials.create=true'])
raise 'Must not adopt an external Secret implicitly' if status.success?
_, _, status = render(package, source, lookup, {}, ['--set', 'coverity.credentials.create=true'])
raise 'First install must require credentials' if status.success?
docs, err, status = render(package, source, lookup, {}, ['--set', 'coverity.credentials.create=true',
  '--set-string', 'coverity.credentials.username=fixture-user', '--set-string', 'coverity.credentials.password=fixture$pass'])
raise err unless status.success?
raise 'First install failed' unless Base64.decode64(docs[0]['data']['password']) == 'fixture$pass'
puts 'PASS: credential reuse, password-only rotation, CA preservation, disabled-scan retention, external Secret ownership and initial creation (dummy inputs)'
