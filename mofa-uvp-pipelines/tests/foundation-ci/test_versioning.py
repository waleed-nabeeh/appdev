"""Real local Git tests for immutable catalog writes and concurrent pushes."""
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('foundation_versioning', ROOT / 'pipelines/chart/files/foundation_versioning.py')
fv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fv)


class CatalogTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.remote = self.root / 'remote'
        self.remote.mkdir()
        self.git(self.remote, 'init', '-q', '-b', 'master')
        self.git(self.remote, 'config', 'user.name', 'Test')
        self.git(self.remote, 'config', 'user.email', 'test@example.invalid')
        self.git(self.remote, 'config', 'receive.denyCurrentBranch', 'updateInstead')
        (self.remote / 'environments').mkdir()
        (self.remote / 'environments/state.yaml').write_text('existing: keep\n')
        self.git(self.remote, 'add', '.')
        self.git(self.remote, 'commit', '-qm', 'seed')
        self.catalog = object.__new__(fv.Catalog)
        self.catalog.config = {'revision': 'master'}
        self.catalog.url = str(self.remote)
        self.catalog.env = dict(os.environ, GIT_TERMINAL_PROMPT='0')
        self.catalog.directory = 'foundation'
        self.record = fv.artifact('oci://registry.invalid/charts', 'example', '1.2.3', 'sha256:' + 'a'*64,
                                  'https://git.invalid/source', 'b'*40)
        self.key = fv.chart_key(self.record)

    def tearDown(self):
        self.temp.cleanup()

    def git(self, cwd, *args):
        return subprocess.run(['git', *args], cwd=cwd, check=True, text=True, capture_output=True).stdout.strip()

    def test_record_is_immutable_and_reuses_original_provenance(self):
        first = self.catalog.write({self.key: self.record})
        second = self.catalog.write({self.key: dict(self.record, sourceCommit='c'*40)})
        self.assertEqual(first, second)
        self.assertEqual(self.catalog.read(self.key), self.record)
        self.assertEqual((self.remote / 'environments/state.yaml').read_text(), 'existing: keep\n')
        with self.assertRaisesRegex(ValueError, 'conflicts'):
            self.catalog.write({self.key: dict(self.record, digest='sha256:'+'d'*64)})

    def test_concurrent_push_retries_without_losing_other_records(self):
        original = self.catalog.git
        raced = []
        def race(directory, *args, **kwargs):
            if args[0] == 'push' and not raced:
                raced.append(True)
                (self.remote / 'other.txt').write_text('concurrent')
                self.git(self.remote, 'add', 'other.txt')
                self.git(self.remote, 'commit', '-qm', 'concurrent')
            return original(directory, *args, **kwargs)
        self.catalog.git = race
        self.catalog.write({self.key: self.record})
        self.assertEqual((self.remote / 'other.txt').read_text(), 'concurrent')
        self.assertEqual(self.catalog.read(self.key), self.record)

    def test_paths_and_symlinks_are_rejected(self):
        with self.assertRaises(ValueError):
            self.catalog.path(self.remote, '../../escape.yaml')
        (self.remote / 'foundation').symlink_to(self.root / 'outside')
        with self.assertRaises(ValueError):
            self.catalog.path(self.remote, self.key)

    def test_configuration_conflict_fails_instead_of_overwriting(self):
        key = 'configurations/3scale/target/' + 'a'*40 + '.yaml'
        self.catalog.write({key: {'files': {'values.yaml': 'a'}}})
        with self.assertRaises(ValueError):
            self.catalog.write({key: {'files': {'values.yaml': 'b'}}})


if __name__ == '__main__':
    unittest.main()
