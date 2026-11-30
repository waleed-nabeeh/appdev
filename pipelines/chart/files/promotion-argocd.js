'use strict';

function check(ok, message) { if (!ok) throw Error(message); }
function name(value) { return typeof value === 'string' && value.length <= 253 && /^[a-z0-9]([-a-z0-9.]*[a-z0-9])?$/.test(value); }
async function deploy(api, input, sleep, now, yaml = require('./vendor/js-yaml.js')) {
  check(['validate', 'sync'].includes(input.action), 'Invalid Argo action');
  check(['prod', 'dr'].includes(input.environment), 'Select target-environment prod or dr');
  check((input.action === 'validate' && !input.revision) || /^[a-f0-9]{40}$/.test(input.revision),
    'Invalid GitOps SHA; leave preflight input empty or supply a full SHA, and use the resolved SHA for sync');
  const enabled = String(input.enabled ?? 'true');
  check(['true', 'false'].includes(enabled), 'sync-argocd must be true or false');
  if (enabled === 'false') return input.action === 'validate' ? 'gitops-only-validated' : 'gitops-updated';
  check(name(input.namespace) && input.namespace.length <= 63 && !input.namespace.includes('.') && name(input.root), 'Provide argo-namespace and argo-root-application');
  const target = input.config.targets.find(t => t.name === input.environment);
  check(target, 'Missing environment mapping');
  const selected = input.action === 'validate' ?
    (input.services.trim() === 'all' ? input.config.catalog.map(s => s.name) : input.services.split(',').map(s => s.trim())) : [];
  check(selected.every(s => input.config.catalog.some(c => c.name === s)), 'Invalid selected service for Argo deployment');
  const applications = input.action === 'validate' ? [...new Set(selected)].map(s => target.applicationPrefix + s) : input.applications.split(',');
  check(applications.length && applications.every(name) && !applications.includes(input.root), 'Invalid or empty child Application selection');
  check(new Set(applications).size === applications.length, 'Duplicate child Applications');
  const prefix = '/apis/argoproj.io/v1alpha1/namespaces/' + input.namespace + '/applications/';
  const get = app => api('GET', prefix + app);
  const root = await get(input.root);
  const source = root.spec?.source;
  check(source?.repoURL === input.repository && typeof source.targetRevision === 'string' && source.targetRevision.replace(/^refs\/heads\//, '') === input.branch.replace(/^refs\/heads\//, ''), 'Argo root must track the configured GitOps repository and branch');
  const path = require('node:path').posix;
  const values = (source.helm?.valueFiles || []).map(file => path.normalize(path.join(source.path || '', file)));
  check(values.includes(target.file), 'Argo root does not load the selected target values file');
  check(!input.config.targets.some(t => t.name !== input.environment && values.includes(t.file)), 'Argo root also loads the other environment; use isolated PROD/DR roots');
  check(!root.spec.syncPolicy?.automated || root.spec.syncPolicy.automated.enabled === false, 'Promotion root must have automatic sync disabled');
  // Fail before Git writes if the pipeline SA cannot operate on every selected Application.
  for (const app of [input.root, ...applications]) {
    for (const verb of ['get', 'patch']) {
      const access = await api('POST', '/apis/authorization.k8s.io/v1/selfsubjectaccessreviews', {
        apiVersion: 'authorization.k8s.io/v1', kind: 'SelfSubjectAccessReview',
        spec: {resourceAttributes: {namespace: input.namespace, group: 'argoproj.io', resource: 'applications', name: app, verb}}
      });
      check(access.status?.allowed === true, 'Pipeline ServiceAccount needs ' + verb + ' on Application ' + input.namespace + '/' + app);
    }
  }
  if (input.action === 'validate') return 'validated';
  check(/^[a-f0-9]{40}$/.test(input.revision) && name(input.run), 'Invalid GitOps revision or TaskRun identity');
  const start = async (appName, revision, expectedSource = source) => {
    const app = await get(appName);
    check(JSON.stringify(app.spec?.source) === JSON.stringify(expectedSource), 'Application source changed before sync: ' + appName);
    check(!app.operation && app.status?.operationState?.phase !== 'Running', 'Application already has an active operation: ' + appName);
    check(!app.spec?.sources && app.spec?.source, 'Only single-source Applications are supported: ' + appName);
    check(!app.spec.syncPolicy?.automated || app.spec.syncPolicy.automated.enabled === false, 'Child Application must have automatic sync disabled: ' + appName);
    const token = input.run + ':' + appName;
    await api('PATCH', prefix + appName, {
      metadata: {resourceVersion: app.metadata.resourceVersion},
      operation: {initiatedBy: {username: 'tekton-promotion'}, info: [{name: 'mofa-promotion', value: token}], sync: {revision, prune: false}}
    });
    return {name: appName, token, revision};
  };
  const wait = async (operations, timeout, requireHealth = true) => {
    const deadline = now() + timeout;
    while (now() < deadline) {
      let complete = true;
      for (const operation of operations) {
        const app = await get(operation.name);
        const state = app.status?.operationState;
        const ours = state?.operation?.info?.some(info => info.name === 'mofa-promotion' && info.value === operation.token);
        if (ours && ['Failed', 'Error', 'Terminating'].includes(state.phase)) throw Error('Argo synchronization failed: ' + operation.name);
        const correctRevision = operation.name !== input.root || state?.syncResult?.revision === operation.revision;
        if (!(ours && state.phase === 'Succeeded' && correctRevision && app.status?.sync?.status === 'Synced' && (!requireHealth || app.status?.health?.status === 'Healthy'))) complete = false;
      }
      if (complete) return;
      await sleep(5000);
    }
    throw Error('Timed out waiting for Argo Synced/Healthy; inspect Applications before retrying');
  };
  // App-of-apps health can depend on children; synchronize it before waiting on child health.
  await wait([await start(input.root, input.revision)], 15 * 60 * 1000, false);
  const {parseImages} = require('./application-promotion.js');
  const entries = parseImages(input.images, input.config);
  check(entries.length === applications.length && entries.every(e => applications.includes(target.applicationPrefix + e.service)), 'Argo selection differs from verified image selection');
  const checked = [];
  for (const appName of applications) {
    const app = await get(appName);
    const entry = entries.find(e => target.applicationPrefix + e.service === appName);
    const helm = app.spec?.source?.helm || {};
    const inline = yaml.load(helm.values || '{}', {schema: yaml.JSON_SCHEMA}) || {};
    const image = {...inline.image, ...helm.valuesObject?.image};
    for (const parameter of helm.parameters || []) {
      if (parameter.name === 'image.repository') image.repository = parameter.value;
      if (parameter.name === 'image.tag') image.tag = parameter.value;
    }
    check(image.repository === entry.repository && image.tag === entry.tag, 'Argo child image differs from promoted image: ' + appName);
    // Child chart revisions are independent of the parent Git commit.
    check(typeof app.spec?.source?.targetRevision === 'string' && app.spec.source.targetRevision, 'Missing child chart revision: ' + appName);
    checked.push({name: appName, revision: app.spec.source.targetRevision, source: app.spec.source});
  }
  const operations = [];
  for (const child of checked) {
    operations.push(await start(child.name, child.revision, child.source));
  }
  await wait(operations, 30 * 60 * 1000);
  return 'synced-healthy';
}
module.exports = {deploy};
if (require.main === module) {
  const fs = require('node:fs');
  const {kubeClient} = require('/config/backend-dispatch.js');
  deploy(kubeClient(fs, require('node:https')), {
    enabled: process.env.SYNC_ENABLED, action: process.env.ACTION, environment: process.env.TARGET_ENVIRONMENT,
    namespace: process.env.ARGO_NAMESPACE, root: process.env.ARGO_ROOT,
    images: process.env.IMAGES || '', applications: process.env.APPLICATIONS || '', services: process.env.SERVICES || 'all',
    revision: process.env.GITOPS_COMMIT, repository: process.env.GITOPS_URL,
    branch: process.env.GITOPS_BRANCH, run: process.env.RUN_ID,
    config: JSON.parse(fs.readFileSync('/config/promotion.json', 'utf8'))
  }, ms => new Promise(resolve => setTimeout(resolve, ms)), Date.now, require('/config/js-yaml.js'))
    .then(status => {fs.writeFileSync('/tekton/results/deployment-status', status); console.log(status);})
    .catch(error => {console.error(error.message); process.exitCode = 1;});
}
