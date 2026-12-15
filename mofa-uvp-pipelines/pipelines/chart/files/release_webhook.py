"""Configure the release status-change subscription before proposing a release."""
import base64
import copy
import json
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import urlsplit, urlunsplit

import release_prepare as rp
from foundation_versioning import require

GUID = r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}'
EVENT = 'git.pullrequest.updated'
ROUTE = 'release-merge-webhook'


def route_url(namespace):
    result = subprocess.run(['oc', '-n', namespace, 'get', 'route', ROUTE, '-o', 'json'],
                            capture_output=True, text=True, timeout=45)
    require(result.returncode == 0, 'Cannot read release webhook Route; check Helm installation and pipeline Route get permission')
    route = json.loads(result.stdout)
    spec = route.get('spec', {})
    host = spec.get('host', '')
    require(re.fullmatch(r'[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?', host) and '.' in host and '..' not in host,
            'Release webhook Route has no valid host')
    require(spec.get('tls', {}).get('termination') == 'edge' and spec.get('to', {}).get('name') == 'el-release-merge' and
            not spec.get('path'), 'Release webhook Route differs from the expected HTTPS listener')
    require(any(i.get('host') == host and any(c.get('type') == 'Admitted' and c.get('status') == 'True'
                for c in i.get('conditions', [])) for i in route.get('status', {}).get('ingress', [])),
            'Release webhook Route is not admitted yet; check router status and retry Prepare')
    return 'https://' + host


def credentials(path):
    require(path.is_file() and path.stat().st_size <= 8192, 'Existing webhook authentication Secret is missing or invalid')
    header = path.read_text().strip()
    require(header.startswith('Basic '), 'Webhook Secret authorization must contain HTTP Basic authentication')
    try:
        value = base64.b64decode(header[6:], validate=True).decode('utf-8')
    except (ValueError, UnicodeError):
        raise ValueError('Webhook Secret contains invalid Basic authentication') from None
    user, separator, password = value.partition(':')
    require(separator and user and password and not any(ord(c) < 32 or ord(c) == 127 for c in value),
            'Webhook Basic authentication requires a username and password without control characters')
    return user, password


def setup(config, namespace, auth_path=Path('/credentials/webhook/authorization'), api_factory=rp.Azure):
    require(config['revision'] == 'ocp', 'Automatic release webhook setup is restricted to ocp')
    url = route_url(namespace)
    user, password = credentials(auth_path)
    git = rp.transport(config['repository'], config['revision'])
    repo_api = api_factory(git, config.get('apiVersion', '6.0'))
    repository = repo_api.call('GET', '')
    repo_id, project_id = repository.get('id', ''), repository.get('project', {}).get('id', '')
    require(re.fullmatch(GUID, repo_id) and re.fullmatch(GUID, project_id) and
            repository.get('remoteUrl') == config['repository'], 'Azure release repository identity differs')
    parsed = urlsplit(config['repository'])
    project_path = parsed.path.rsplit('/_git/', 1)[0]
    collection = project_path.rsplit('/', 1)[0]
    require(collection, 'Expected an Azure collection/project Git repository URL')
    hooks = copy.copy(repo_api)
    hooks.base = urlunsplit((parsed.scheme, parsed.netloc, collection + '/_apis/hooks', '', ''))
    hooks.api_version = '6.0'
    try:
        descriptor = hooks.call('GET', '/consumers/webHooks/actions/httpRequest')
        inputs = {d['id'] for d in descriptor.get('inputDescriptors', [])}
        auth = ({'basicAuthUsername': user, 'basicAuthPassword': password}
                if {'basicAuthUsername', 'basicAuthPassword'} <= inputs else
                {'basicAuthCredentials': user + ':' + password} if 'basicAuthCredentials' in inputs else None)
        require(auth is not None, 'Azure webhook consumer does not advertise supported Basic authentication inputs')
        desired = {'publisherId': 'tfs', 'eventType': EVENT, 'resourceVersion': '1.0',
                   'consumerId': 'webHooks', 'consumerActionId': 'httpRequest', 'status': 'enabled',
                   'publisherInputs': {'projectId': project_id, 'repository': repo_id, 'branch': 'ocp',
                                       'notificationType': 'StatusUpdateNotification'},
                   'consumerInputs': {'url': url, 'resourceDetailsToSend': 'all', 'messagesToSend': 'none',
                                      'detailedMessagesToSend': 'none', 'acceptUntrustedCerts': 'false', **auth}}
        existing = hooks.call('GET', '/subscriptions', query={'publisherId': 'tfs', 'eventType': EVENT,
                              'consumerId': 'webHooks', 'consumerActionId': 'httpRequest'}).get('value', [])
        matches = [s for s in existing if s.get('publisherId') == 'tfs' and s.get('eventType') == EVENT and
                   s.get('consumerId') == 'webHooks' and s.get('consumerActionId') == 'httpRequest' and
                   s.get('consumerInputs', {}).get('url', '').rstrip('/') == url and
                   s.get('publisherInputs', {}).get('projectId') == project_id and
                   s.get('publisherInputs', {}).get('repository') in ('', None, repo_id)]
        require(len(matches) <= 1, 'Multiple Azure subscriptions target the release Route; keep one intended subscription before retrying')
        if matches:
            current = matches[0]
            publisher = current.get('publisherInputs', {})
            require(publisher.get('repository') == repo_id and publisher.get('branch') in ('ocp', 'refs/heads/ocp'),
                    'Existing release Route subscription has different repository/branch filters; review it in Azure before retrying')
            identity = current.get('id', '')
            require(re.fullmatch(GUID, identity), 'Azure webhook subscription has an invalid identity')
            desired['id'] = identity
            # Refresh masked credentials from the Secret; never print the request or response.
            result = hooks.call('PUT', '/subscriptions/' + identity, body=desired)
            require(result.get('id') == identity, 'Azure returned another webhook subscription identity')
            action = 'reused/updated'
        else:
            result = hooks.call('POST', '/subscriptions', body=desired)
            identity = result.get('id', '')
            require(re.fullmatch(GUID, identity), 'Azure did not return a webhook subscription ID')
            action = 'created'
        require(result.get('status') == 'enabled' and result.get('eventType') == EVENT and
                result.get('consumerInputs', {}).get('url', '').rstrip('/') == url and
                all(result.get('publisherInputs', {}).get(k) == v for k, v in desired['publisherInputs'].items() if k != 'branch') and
                result.get('publisherInputs', {}).get('branch') in ('ocp', 'refs/heads/ocp'),
                'Azure webhook response differs from the requested enabled release subscription')
    except ValueError as error:
        # The shared API client emits sanitized errors, never response bodies or credentials.
        raise ValueError(str(error).replace('Azure release PR', 'Azure service-hook') + '; check Azure View/Create/Edit service-hook subscription permissions. '
                         'If setup is managed by the team, set releasePreparation.configureWebhook=false') from None
    print('Release webhook ' + action + ': ' + identity + ' -> ' + url, flush=True)
    return identity


if __name__ == '__main__':
    try:
        config = rp.read_yaml(Path('/configuration/config.yaml'), projected_root=Path('/configuration'))
        setup(config, os.environ['RUN_NAMESPACE'])
    except Exception as error:
        print('Release webhook setup failed: ' + (str(error) if isinstance(error, ValueError) else
              'check Route, existing authentication Secret, Azure connectivity and CA trust'), flush=True)
        raise SystemExit(1)
