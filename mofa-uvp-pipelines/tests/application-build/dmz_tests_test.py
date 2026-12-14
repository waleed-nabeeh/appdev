"""VM test commands and signing-tool resolution without network or customer access."""
import gzip
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

FILES = Path(__file__).resolve().parents[2] / 'pipelines/chart/files'


class VmUnitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root / 'source'
        (self.source / 'services/acl').mkdir(parents=True)
        (self.source / 'apps/admin-portal').mkdir(parents=True)
        (self.source / 'services/acl/Acl.Tests.csproj').touch()
        self.creds = self.root / 'creds'
        self.creds.mkdir()
        (self.creds / 'npm_token').write_text('private-npm-token')
        (self.creds / 'nuget.config').write_text('<configuration/>')
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.calls = self.root / 'calls'
        for tool in ('dotnet', 'npm', 'npx'):
            p = self.bin / tool
            p.write_text('''#!/usr/bin/env python3
import os,sys,json,pathlib
name=pathlib.Path(sys.argv[0]).name
with open(os.environ['CALLS'],'a') as f:f.write(json.dumps([name]+sys.argv[1:])+'\\n')
if name==os.environ.get('FAIL_TOOL'):sys.exit(29)
if name=='dotnet' and sys.argv[1]=='test':
 out=pathlib.Path(sys.argv[sys.argv.index('--results-directory')+1]);out.mkdir(parents=True,exist_ok=True)
 logger=next(x for x in sys.argv if x.startswith('trx;LogFileName='));filename=logger.split('=',1)[1]
 (out/filename).write_text('<Counters total="1" executed="'+os.environ.get('EXECUTED','1')+'" />')
if name=='npm':assert pathlib.Path(os.environ['NPM_CONFIG_USERCONFIG']).is_file()
''')
            p.chmod(0o700)
        self.env = dict(os.environ, PATH=str(self.bin) + ':' + os.environ['PATH'], CALLS=str(self.calls),
                        UNIT_TEST_WORKSPACE=str(self.source), UNIT_TEST_CREDENTIALS=str(self.creds),
                        UNIT_TEST_HOME=str(self.root / 'home'), TEST_SCOPE='backend',
                        TEST_PROJECT='acl.csproj', TEST_ROOT='services/acl')

    def run_tests(self, **changes):
        return subprocess.run(['bash', str(FILES / 'dmz-unit-tests.sh')], env=dict(self.env, **changes), capture_output=True, text=True)

    def test_backend_executes_test_project_not_application_project(self):
        r = self.run_tests()
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = self.calls.read_text()
        self.assertIn('Acl.Tests.csproj', calls)
        self.assertNotIn('"acl.csproj"', calls)
        self.assertIn('"--no-restore"', calls)
        self.assertTrue((self.root / 'home/.nuget/NuGet/NuGet.Config').exists())

    def test_missing_backend_test_project_fails(self):
        (self.source / 'services/acl/Acl.Tests.csproj').unlink()
        r = self.run_tests()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('No backend test project', r.stderr)

    def test_zero_executed_tests_fails(self):
        self.assertNotEqual(self.run_tests(EXECUTED='0').returncode, 0)

    def test_dotnet_failure_stops_the_stage(self):
        self.assertNotEqual(self.run_tests(FAIL_TOOL='dotnet').returncode, 0)

    def test_frontend_runs_nonwatch_tests_and_keeps_credentials_outside_source(self):
        r = self.run_tests(TEST_SCOPE='frontend', TEST_PROJECT='admin-portal', TEST_ROOT='apps/admin-portal')
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = self.calls.read_text()
        self.assertIn('"--watch=false"', calls)
        self.assertIn('"--passWithNoTests=false"', calls)
        self.assertNotIn('private-npm-token', calls + r.stdout + r.stderr)
        self.assertFalse((self.source / '.npmrc').exists())

    def test_frontend_failure_stops_the_stage(self):
        self.assertNotEqual(self.run_tests(TEST_SCOPE='frontend', TEST_PROJECT='admin-portal', TEST_ROOT='apps/admin-portal', FAIL_TOOL='npx').returncode, 0)

    def test_path_escape_fails(self):
        self.assertNotEqual(self.run_tests(TEST_ROOT='../').returncode, 0)


class CosignResolution(unittest.TestCase):
    def test_prefers_packaged_clients_and_uses_internal_service_only_as_fallback(self):
        for mode in ('executable', 'archive', 'fallback'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as d:
                root = Path(d); bins = root / 'bin'; bins.mkdir(); assets = root / 'assets'; assets.mkdir()
                binary = b'#!/bin/sh\necho fixture-cosign\n'
                if mode == 'executable':
                    (bins / 'cosign').write_bytes(binary); (bins / 'cosign').chmod(0o700)
                if mode == 'archive':
                    (assets / 'cosign-amd64.gz').write_bytes(gzip.compress(binary))
                curl = bins / 'curl'
                curl.write_text('''#!/usr/bin/env python3
import gzip,os,pathlib,sys
pathlib.Path(os.environ['CALLED']).touch()
assert sys.argv[-3].startswith('https://internal.example/clients/linux/')
pathlib.Path(sys.argv[-1]).write_bytes(gzip.compress(b'#!/bin/sh\\necho fixture-cosign\\n'))
'''); curl.chmod(0o700)
                target = root / 'cosign-result'
                env = dict(os.environ, PATH=str(bins) + ':/usr/bin:/bin', COSIGN_ASSET_ROOTS=str(assets),
                           COSIGN_PATH=str(target), RHTAS_CLIENT_URL='https://internal.example', CALLED=str(root / 'called'))
                r = subprocess.run(['bash', '-euo', 'pipefail', str(FILES / 'resolve-cosign.sh')], env=env, capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual((root / 'called').exists(), mode == 'fallback')
                self.assertEqual(subprocess.check_output([str(target)], text=True).strip(), 'fixture-cosign')


if __name__ == '__main__':
    unittest.main()
