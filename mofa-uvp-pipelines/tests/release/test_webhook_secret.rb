#!/usr/bin/env ruby
require 'yaml'
require 'json'
require 'base64'
require 'open3'
require 'tmpdir'
require 'fileutils'

root = File.expand_path('../..', __dir__)
lookup = '(lookup "v1" "Secret" .Release.Namespace .Values.releaseLifecycle.triggers.authSecret)'
source = File.read(File.join(root, 'pipelines/chart/templates/release-webhook-auth.yaml'))
raise 'Missing live lookup' unless source.include?(lookup)
header = 'Basic ' + Base64.strict_encode64('fixture-user:fixture-password')
owned = {'metadata'=>{'annotations'=>{'meta.helm.sh/release-name'=>'release-pipeline',
         'meta.helm.sh/release-namespace'=>'devops'}}, 'data'=>{'authorization'=>Base64.strict_encode64(header)}}

def render(root, source, lookup, existing, extra=[])
  Dir.mktmpdir('release-auth-test') do |dir|
    File.write(File.join(dir,'Chart.yaml'), "apiVersion: v2\nname: release-auth-test\nversion: 1.0.0\n")
    FileUtils.mkdir_p(File.join(dir,'templates'))
    fixture = '(fromJson ' + JSON.generate(JSON.generate(existing)) + ')'
    File.write(File.join(dir,'templates/secret.yaml'), source.sub(lookup, fixture))
    out, err, status = Open3.capture3('helm','template','release-pipeline',dir,'-n','devops',
      '-f',File.join(root,'pipelines/chart/values.yaml'),'-f',File.join(root,'config/application-build/values.yaml'),'--set','releaseLifecycle.triggers.credentials.create=false',*extra)
    [YAML.load_stream(out).compact, err, status.success?]
  end
end

docs, _, ok = render(root, source, lookup, owned)
raise 'Existing owned Secret must survive normal upgrade' unless ok && docs[0]['data']==owned['data']
docs, _, ok = render(root, source, lookup, owned, ['--set','releaseLifecycle.triggers.credentials.create=true'])
raise 'Enabled creation must reuse existing owned credentials without a file' unless ok && docs[0]['data']==owned['data']
docs, _, ok = render(root, source, lookup, owned, ['--set','releaseLifecycle.enabled=false'])
raise 'Disabling release flow must retain owned credentials' unless ok && docs[0]['data']==owned['data']
external = {'metadata'=>{},'data'=>owned['data']}
docs, _, ok = render(root,source,lookup,external)
raise 'External Secret must remain unmanaged' unless ok && docs.empty?
_, _, ok = render(root,source,lookup,external,['--set','releaseLifecycle.triggers.credentials.create=true'])
raise 'Do not silently adopt an external Secret' if ok
_, _, ok = render(root,source,lookup,{},['--set','releaseLifecycle.triggers.credentials.create=true'])
raise 'First creation must need credentials' if ok
Dir.mktmpdir('release-auth-input') do |dir|
  file = File.join(dir,'authorization')
  File.write(file,header)
  flags = ['--set','releaseLifecycle.triggers.credentials.create=true','--set-file',
           'releaseLifecycle.triggers.credentials.authorization='+file]
  docs, _, ok = render(root,source,lookup,{},flags)
  raise 'Initial creation failed' unless ok && Base64.strict_decode64(docs[0]['data']['authorization'])==header
  rotated = 'Basic '+Base64.strict_encode64('fixture-user:rotated-password')
  File.write(file,rotated)
  docs, _, ok = render(root,source,lookup,owned,['--set-file','releaseLifecycle.triggers.credentials.authorization='+file])
  raise 'Explicit rotation failed' unless ok && Base64.strict_decode64(docs[0]['data']['authorization'])==rotated
  File.write(file,"fixture-password\n")
  raw_flags = ['--set','releaseLifecycle.triggers.credentials.create=true','--set-file',
               'releaseLifecycle.triggers.credentials.password='+file]
  docs, _, ok = render(root,source,lookup,{},raw_flags)
  expected = 'Basic '+Base64.strict_encode64('azure-devops:fixture-password')
  raise 'Plain password file bootstrap failed' unless ok && Base64.strict_decode64(docs[0]['data']['authorization'])==expected
  File.write(file,"fixture-password\r\n")
  docs, _, ok = render(root,source,lookup,{},raw_flags)
  raise 'CRLF password file failed' unless ok && Base64.strict_decode64(docs[0]['data']['authorization'])==expected
  File.write(file,"fixture-password\n\n")
  docs, _, ok = render(root,source,lookup,{},raw_flags)
  raise 'Trailing blank lines must not change the password' unless ok && Base64.strict_decode64(docs[0]['data']['authorization'])==expected
  File.write(file,"invalid\nsecond-line")
  _, err, ok = render(root,source,lookup,{},raw_flags)
  raise 'Multiline password accepted or misleading error' if ok || !err.include?('password file contains multiple lines')
  File.write(file,'Bearer invalid')
  _, _, ok = render(root,source,lookup,{},flags)
  raise 'Invalid authorization accepted' if ok
end
puts 'PASS: webhook Secret first creation, upgrade reuse, disabled retention, rotation and external ownership'
