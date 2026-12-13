"""Exercise orchestration/failure handling; real compiler tests are separate."""
import os
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[2] / 'pipelines/chart/files/coverity-scan.sh'
SHA = 'a' * 40


class CoverityScan(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root / 'source'
        (self.source / 'apps/admin-portal').mkdir(parents=True)
        (self.source / 'acl.csproj').touch()
        (self.source / 'services/acl').mkdir(parents=True)
        (self.source / 'shared').mkdir()
        (self.source / 'libs').mkdir()
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.auth = self.root / 'auth'
        self.auth.mkdir()
        self.calls = self.root / 'calls'
        for tool in ('git', 'dotnet', 'coverity', 'cov-configure', 'cov-build', 'cov-analyze', 'cov-commit-defects', 'cov-manage-im'):
            p = self.bin / tool
            p.write_text('''#!/bin/bash
printf '%s %s\\n' "${0##*/}" "$*" >> "$CALLS"
if [[ "${0##*/}" = git ]]; then
 if [[ "$*" = *rev-parse* ]]; then echo "$ACTUAL_SHA"; else printf 'username=test\\npassword=private-token\\n'; fi
fi
if [[ "${EMIT_PROGRESS:-false}" = true && "${0##*/}" != git ]]; then echo "${0##*/} tool-progress"; echo "${0##*/} tool-stderr" >&2; fi
if [[ "${EMIT_CHATTER:-false}" = true && "${0##*/}" = coverity ]]; then
 echo '[INFO] Executing command: internal-capture /long/path'
 echo '[STATUS] Running source analysis'
 echo '[WARN] Capture warning for review'
 echo 'Capture summary:'
 echo '    INCOMPLETE: 2'
 echo '************'
fi
if [[ "${0##*/}" = "${SLOW_TOOL:-}" ]]; then
 echo "private-tool-detail"; sleep 3
fi
if [[ "${0##*/}" = coverity && "${OMIT_COUNT:-false}" != true ]]; then echo "    FILES CAPTURED: ${CAPTURE_COUNT:-2}"; fi
[[ "${0##*/}" != "${FAIL_TOOL:-}" ]]
''')
            p.chmod(0o700)
        self.env = dict(os.environ, PATH=str(self.bin) + ':' + os.environ['PATH'],
                        SOURCE=str(self.root), GIT_CREDENTIALS=str(self.root), SCOPE='frontend',
                        SERVICE='admin-portal', PROJECT='admin-portal', CAPTURE_PATHS='apps/admin-portal/', SOURCE_COMMIT=SHA,
                        ACTUAL_SHA=SHA, SOURCE_URL='https://git.example/repo', RUN_NAME='test-run',
                        STREAM='existing-stream', UPLOAD='false', SERVER_URL='https://coverity.example:8443',
                        COVERITY_AUTH_DIR=str(self.auth), CALLS=str(self.calls))

    def run_scan(self, **changes):
        return subprocess.run(['bash', str(SCRIPT)], env=dict(self.env, **changes), capture_output=True, text=True)

    def test_progress_heartbeat_preserves_private_logs(self):
        r = self.run_scan(SLOW_TOOL='coverity', COVERITY_HEARTBEAT_SECONDS='1')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('Coverity capture started: admin-portal', r.stdout)
        self.assertIn('Coverity capture running: admin-portal', r.stdout)
        self.assertIn('Coverity capture passed: admin-portal', r.stdout)
        self.assertIn('elapsed ', r.stdout)
        self.assertNotIn('private-tool-detail', r.stdout + r.stderr)
        self.assertIn('private-tool-detail', (self.root / 'coverity-admin-portal/capture.log').read_text())

    def test_live_tool_stdout_and_stderr_are_saved_and_streamed(self):
        r = self.run_scan(COVERITY_STREAM_LOGS='true', EMIT_PROGRESS='true')
        self.assertEqual(r.returncode, 0, r.stderr)
        for tool, stage in [('coverity', 'capture'), ('cov-analyze', 'analysis')]:
            for message in [tool + ' tool-progress', tool + ' tool-stderr']:
                self.assertIn(message, r.stdout)
                self.assertIn(message, (self.root / ('coverity-admin-portal/' + stage + '.log')).read_text())

    def test_live_tool_failure_is_not_hidden_by_tee(self):
        r = self.run_scan(COVERITY_STREAM_LOGS='true', EMIT_PROGRESS='true', FAIL_TOOL='cov-analyze')
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('cov-analyze tool-stderr', r.stdout)
        self.assertIn('Coverity analysis failed', r.stderr)
        self.assertNotIn('Coverity analysis passed', r.stdout)

    def test_progress_logs_keep_phases_warnings_and_summaries(self):
        r = self.run_scan(COVERITY_STREAM_LOGS='true', EMIT_CHATTER='true')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('[STATUS] Running source analysis', r.stdout)
        self.assertIn('[WARN] Capture warning for review', r.stdout)
        self.assertIn('INCOMPLETE: 2', r.stdout)
        self.assertNotIn('Executing command:', r.stdout)
        self.assertNotIn('************', r.stdout)
        self.assertIn('Executing command:', (self.root / 'coverity-admin-portal/capture.log').read_text())

    def test_full_logs_keep_internal_commands_when_requested(self):
        r = self.run_scan(COVERITY_STREAM_LOGS='true', EMIT_CHATTER='true', COVERITY_LOG_DETAIL='full')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('Executing command:', r.stdout)

    def test_server_check_lists_only_and_keeps_password_off_arguments(self):
        (self.auth / 'username').write_text('scanner')
        (self.auth / 'password').write_text('secret-password')
        server_script = SCRIPT.with_name('coverity-server-check.sh')
        r = subprocess.run(['bash', str(server_script)], env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = self.calls.read_text()
        self.assertIn('--mode streams --show --fields stream,language', calls)
        self.assertIn('--on-new-cert distrust', calls)
        self.assertNotIn('--add', calls)
        self.assertNotIn('--update', calls)
        self.assertNotIn('secret-password', calls + r.stdout + r.stderr)

    def test_server_check_failure_is_not_success(self):
        (self.auth / 'auth-key').write_text('private-key')
        r = subprocess.run(['bash', str(SCRIPT.with_name('coverity-server-check.sh'))],
                           env=dict(self.env, FAIL_TOOL='cov-manage-im'), capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn('stream listing completed', r.stdout)

    def test_frontend_local_no_upload(self):
        r = self.run_scan()
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = self.calls.read_text()
        self.assertIn('--disable-build-command-inference --language javascript', calls)
        self.assertIn('(apps/admin-portal/|libs/)', calls)
        self.assertNotIn('cov-commit-defects', calls)

    def test_backend_buildless_skips_restore_build_and_feed_credentials(self):
        r = self.run_scan(SCOPE='backend', SERVICE='acl-service', PROJECT='acl.csproj', CAPTURE_PATHS='services/acl/')
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = self.calls.read_text()
        self.assertIn('--disable-build-command-inference --language csharp', calls)
        self.assertIn('(services/acl/|shared/)', calls)
        self.assertNotIn('dotnet', calls)
        self.assertNotIn('credential fill', calls)
        self.assertIn('Coverity capture verified: 2 files', r.stdout)

    def test_empty_or_missing_capture_summary_blocks_analysis(self):
        for settings in [dict(CAPTURE_COUNT='0'), dict(OMIT_COUNT='true')]:
            with self.subTest(settings=settings):
                self.calls.unlink(missing_ok=True)
                r = self.run_scan(**settings)
                self.assertNotEqual(r.returncode, 0)
                self.assertNotIn('cov-analyze', self.calls.read_text())

    def test_wrong_commit_stops_before_capture(self):
        self.assertNotEqual(self.run_scan(ACTUAL_SHA='b' * 40).returncode, 0)
        self.assertNotIn('capture', self.calls.read_text())

    def test_invalid_scope_and_service_refused(self):
        self.assertNotEqual(self.run_scan(SCOPE='invalid').returncode, 0)
        self.assertNotEqual(self.run_scan(SERVICE='../unsafe').returncode, 0)
        self.assertFalse(self.calls.exists())

    def test_all_catalog_services_buildless_capture_own_paths(self):
        chart = SCRIPT.parent
        for scope in ('backend', 'frontend'):
            for service in json.loads((chart / (scope + '-services.json')).read_text()):
                with self.subTest(scope=scope, service=service['name']):
                    for path in service['paths']:
                        (self.source / path).mkdir(parents=True, exist_ok=True)
                    if scope == 'backend':
                        project = self.source / service['project']
                        project.parent.mkdir(parents=True, exist_ok=True)
                        project.touch()
                    self.calls.unlink(missing_ok=True)
                    r = self.run_scan(SCOPE=scope, SERVICE=service['name'], PROJECT=service['project'],
                                      CAPTURE_PATHS=','.join(service['paths']))
                    self.assertEqual(r.returncode, 0, r.stderr)
                    calls = self.calls.read_text()
                    for path in service['paths']:
                        self.assertIn(path.replace('.', r'\.'), calls)
                    self.assertIn('--language ' + ('csharp' if scope == 'backend' else 'javascript'), calls)
                    self.assertIn('shared/' if scope == 'backend' else 'libs/', calls)
                    self.assertNotIn('dotnet', calls)
                    self.assertIn('Coverity capture verified: 2 files', r.stdout)

    def test_invalid_paths_and_symlinks_refused(self):
        (self.source / 'escape').symlink_to(self.root, target_is_directory=True)
        for path in ('', '../', '/tmp/', 'apps/missing/', 'apps/admin-portal/,,libs/', 'escape/'):
            with self.subTest(path=path):
                self.calls.unlink(missing_ok=True)
                r = self.run_scan(CAPTURE_PATHS=path)
                self.assertNotEqual(r.returncode, 0)
                self.assertNotIn('coverity capture', self.calls.read_text() if self.calls.exists() else '')

    def test_missing_service_stream_blocks_before_capture(self):
        r = self.run_scan(UPLOAD='true', STREAM='')
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('frontend/admin-portal', r.stderr)
        self.assertFalse(self.calls.exists())

    def test_capture_and_analysis_fail_closed(self):
        for tool in ('coverity', 'cov-analyze'):
            with self.subTest(tool=tool):
                r = self.run_scan(FAIL_TOOL=tool, UPLOAD='true')
                self.assertNotEqual(r.returncode, 0)
                self.assertNotIn('cov-commit-defects', self.calls.read_text())

    def test_key_upload_uses_tls_and_source_sha(self):
        (self.auth / 'auth-key').write_text('private-key')
        (self.auth / 'ca.crt').write_text('test-ca')
        r = self.run_scan(UPLOAD='true')
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = self.calls.read_text()
        self.assertIn('--version ' + SHA, calls)
        self.assertIn('--on-new-cert distrust', calls)
        self.assertIn('--certs ' + str(self.auth / 'ca.crt'), calls)
        self.assertIn('--auth-key-file ' + str(self.auth / 'auth-key'), calls)
        self.assertNotIn('private-key', calls + r.stdout + r.stderr)

    def test_password_upload_no_password_argument(self):
        (self.auth / 'username').write_text('scanner')
        (self.auth / 'password').write_text('secret-password')
        r = self.run_scan(UPLOAD='true')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('--user scanner', self.calls.read_text())
        self.assertNotIn('secret-password', self.calls.read_text() + r.stdout + r.stderr)

    def test_missing_auth_or_http_refused(self):
        self.assertNotEqual(self.run_scan(UPLOAD='true').returncode, 0)
        self.assertNotEqual(self.run_scan(UPLOAD='true', SERVER_URL='http://insecure').returncode, 0)
        self.assertNotIn('cov-commit-defects', self.calls.read_text())

    def test_upload_failure_blocks_success(self):
        (self.auth / 'auth-key').write_text('private-key')
        r = self.run_scan(UPLOAD='true', FAIL_TOOL='cov-commit-defects')
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn('server upload completed', r.stdout)


if __name__ == '__main__':
    unittest.main()
