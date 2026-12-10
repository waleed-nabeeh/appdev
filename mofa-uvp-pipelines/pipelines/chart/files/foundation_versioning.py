"""Foundation artifact catalog; isolated from application version counters."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.parse import urlsplit
import yaml


def require(ok, message):
    if not ok:
        raise ValueError(message)


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def files(directory):
    return {name: hashlib.sha256((directory / name).read_bytes()).hexdigest()
            if (directory / name).is_file() else None
            for name in ('values.yaml', 'openapi.yaml', 'vault-inventory.yaml')}


class Catalog:
    root_directory = "foundation"
    commit_message = "Record Foundation publication/configuration"

    def __init__(self, config):
        self.config = config
        self.url = config['repository']
        parsed = urlsplit(self.url)
        require(parsed.scheme == 'https' and parsed.hostname and not parsed.username
                and not parsed.password and not parsed.query and not parsed.fragment,
                'Versioning URL must be credential-free HTTPS')
        self.directory = config.get('directory', self.root_directory)
        require(self.directory == self.root_directory, 'Records must use their isolated catalog directory')
        self.env = dict(os.environ, GIT_TERMINAL_PROMPT='0')
        result = subprocess.run(['git', 'credential', 'fill'], input='url=' + self.url + '\n\n',
                                text=True, capture_output=True, env=self.env, timeout=25)
        require(result.returncode == 0, 'Versioning Git credential lookup failed')
        fields = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
        require(fields.get('username') and fields.get('password'), 'Versioning Git credentials are missing')
        token = base64.b64encode((fields['username'] + ':' + fields['password']).encode()).decode()
        count = int(self.env.get('GIT_CONFIG_COUNT', '0'))
        for index, value in enumerate(('', 'Authorization: Basic ' + token), count):
            self.env['GIT_CONFIG_KEY_' + str(index)] = 'http.' + self.url + '.extraHeader'
            self.env['GIT_CONFIG_VALUE_' + str(index)] = value
        self.env['GIT_CONFIG_COUNT'] = str(count + 2)

    def git(self, directory, *args, allow_failure=False):
        result = subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', '-c', 'safe.directory=',
                                 '-c', 'safe.directory=' + str(directory), *args], cwd=directory,
                                env=self.env, text=True, capture_output=True, timeout=120)
        require(allow_failure or result.returncode == 0,
                'Versioning Git ' + args[0] + ' failed; check access, branch and TLS trust')
        return result

    def checkout(self, parent):
        self.git(parent, 'check-ref-format', '--branch', self.config['revision'])
        destination = parent / 'repo'
        self.git(parent, 'clone', '--depth', '1', '--no-tags', '--branch', self.config['revision'],
                 '--', self.url, str(destination))
        return destination

    def path(self, repo, key):
        path = repo / self.directory / key
        require(path.resolve().is_relative_to((repo / self.directory).resolve())
                and (repo / self.directory).resolve().is_relative_to(repo.resolve()),
                'Versioning record escapes its isolated catalog directory')
        # Never follow repository-provided symlinks, including a leaf symlink.
        require(not any(p.is_symlink() for p in [path, *(repo / p for p in path.relative_to(repo).parents)]),
                'Symlinks are forbidden in catalog record paths')
        return path

    def read(self, key):
        with tempfile.TemporaryDirectory(prefix='foundation-read-') as directory:
            repo = self.checkout(Path(directory))
            path = self.path(repo, key)
            return yaml.safe_load(path.read_text()) if path.exists() else None

    def write(self, records):
        # Reapply only these immutable records on a fresh remote head after a competing push.
        for attempt in range(3):
            with tempfile.TemporaryDirectory(prefix='foundation-record-') as directory:
                repo = self.checkout(Path(directory))
                changed = []
                for key, record in records.items():
                    path = self.path(repo, key)
                    if path.exists():
                        previous = yaml.safe_load(path.read_text())
                        identity = ('chart', 'registry', 'version', 'digest') if key.startswith('charts/') else tuple(record)
                        require(all(previous.get(k) == record.get(k) for k in identity),
                                'Foundation record conflicts with an existing immutable artifact or configuration')
                        continue
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(yaml.safe_dump(record, sort_keys=False))
                    changed.append(str(path.relative_to(repo)))
                if not changed:
                    return self.git(repo, 'rev-parse', 'HEAD').stdout.strip()
                self.git(repo, 'add', '--', *changed)
                self.git(repo, '-c', 'user.name=MOFA Pipeline', '-c', 'user.email=pipelines@mofa.gov.sa',
                         'commit', '-m', self.commit_message)
                result = self.git(repo, 'push', 'origin', 'HEAD:refs/heads/' + self.config['revision'], allow_failure=True)
                if result.returncode == 0:
                    return self.git(repo, 'rev-parse', 'HEAD').stdout.strip()
                error = result.stderr.lower()
                require(any(marker in error for marker in ('non-fast-forward', 'fetch first', 'remote contains work')),
                        'Versioning push failed; check write permission, branch policy and connectivity')
        raise ValueError('Versioning branch remained busy after three attempts; retry the metadata task')


def artifact(registry, chart, version, digest, repository, commit):
    require(re.fullmatch(r'[a-z0-9][a-z0-9._-]*', chart), 'Invalid chart name')
    require(re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?', version), 'Invalid chart version')
    require(re.fullmatch(r'sha256:[0-9a-f]{64}', digest), 'Invalid chart digest')
    require(re.fullmatch(r'[0-9a-f]{40,64}', commit), 'Invalid captured source commit')
    parsed = urlsplit(repository)
    require(parsed.scheme == 'https' and parsed.hostname and not parsed.username and not parsed.password
            and not parsed.query and not parsed.fragment, 'Invalid source repository URL')
    require(re.fullmatch(r'oci://[A-Za-z0-9][A-Za-z0-9.:-]*(/[A-Za-z0-9._-]+)+', registry), 'Invalid chart registry')
    return {'schemaVersion': 1, 'chart': chart, 'registry': registry, 'version': version, 'digest': digest,
            'sourceRepository': repository, 'sourceCommit': commit}


def chart_key(record):
    return 'charts/' + record['chart'] + '/' + fingerprint(record['registry']) + '/' + record['version'] + '.yaml'


def configuration_key(config, commit):
    require(re.fullmatch(r'[0-9a-f]{40,64}', commit), 'Invalid GitOps commit')
    target = {k: config[k] for k in ('gitopsRepository', 'branch', 'valuesDirectory')}
    return 'configurations/3scale/' + fingerprint(target) + '/' + commit + '.yaml'


if __name__ == '__main__':
    try:
        config = yaml.safe_load(Path('/configuration/config.yaml').read_text())
        record = artifact(*(os.environ[k] for k in ('OCI_REGISTRY', 'CHART_NAME', 'CHART_VERSION',
                                                   'CHART_DIGEST', 'SOURCE_URL', 'SOURCE_COMMIT')))
        commit = Catalog(config).write({chart_key(record): record})
        Path(os.environ['RESULT_PATH']).write_text(commit)
        print('Foundation artifact recorded in versioning repository')
    except (ValueError, KeyError, OSError, subprocess.TimeoutExpired, yaml.YAMLError):
        raise SystemExit('Foundation metadata recording failed; check versioning access and immutable artifact identity')
