'use strict';

function check(ok, message) { if (!ok) throw Error(message); }
function name(value) { return typeof value === 'string' && value.length <= 253 && /^[a-z0-9]([-a-z0-9.]*[a-z0-9])?$/.test(value); }
function rootPlan(root, input, target) {
  const path = require('node:path').posix;
  const sources = root.spec?.sources;
  const branch = value => typeof value === 'string' ? value.replace(/^refs\/heads\//, '') : '';
  let values, sync, snapshot;
  if (sources?.length) {
    check(!root.spec.source && sources.length === 2, 'Root must have exactly a chart source and an external values source');
    const chartIndex = sources.findIndex(s => s.path && s.helm);
    const valuesIndex = sources.findIndex(s => s.ref && !s.path && !s.chart);
    check(chartIndex >= 0 && valuesIndex >= 0 && chartIndex !== valuesIndex, 'Invalid chart/external-values root structure');
    const chart = sources[chartIndex], valuesSource = sources[valuesIndex];
    const expected = input.config.argo?.rootSources?.[input.environment];
    check(expected && chart.repoURL === expected.repository && branch(chart.targetRevision) === branch(expected.revision) && chart.path === expected.path,
      'Argo root chart source differs from the configured repository, branch or path');
    check(valuesSource.repoURL === input.repository && branch(valuesSource.targetRevision) === branch(input.branch), 'Argo external values source must track the configured GitOps repository and branch');
    const marker = '$' + valuesSource.ref + '/';
    values = (chart.helm.valueFiles || []).filter(file => file.startsWith(marker)).map(file => path.normalize(file.slice(marker.length)));
    const chartRevision = root.status?.sync?.revisions?.[chartIndex] || root.status?.sync?.revision;
    if (input.action === 'sync') check(/^[a-f0-9]{40}$/.test(chartRevision), 'Argo root must resolve its chart Git revision before promotion');
    const revisions = [];
    revisions[chartIndex] = chartRevision;
    revisions[valuesIndex] = input.revision;
    sync = {revisions};
    snapshot = sources;
  } else {
    const source = root.spec?.source;
    check(source?.repoURL === input.repository && branch(source.targetRevision) === branch(input.branch), 'Argo root must track the configured GitOps repository and branch; the existing argocd root needs external-values wiring');
    values = (source.helm?.valueFiles || []).map(file => path.normalize(path.join(source.path || '', file)));
    sync = {revision:input.revision};
    snapshot = source;
  }
  check(values.includes(target.file), 'Argo root does not load the selected target values file');
  const otherFiles = Object.entries(input.config.environmentFiles || {}).filter(([env]) => env !== input.environment).flatMap(([,files]) => files);
  check(!input.config.targets.some(t => t.name !== input.environment && values.includes(t.file)) && !otherFiles.some(file => values.includes(file)),
    'Argo root also loads the other environment; use isolated PROD/DR roots');
  return {sync, snapshot};
}
async function deploy(api, input, sleep, now, yaml = require('./vendor/js-yaml.js')) {
  check(['validate', 'sync'].includes(input.action), 'Invalid Argo action');
  check(['prod', 'dr'].includes(input.environment), 'Select target-environment prod or dr');
  check((input.action === 'validate' && !input.revision) || /^[a-f0-9]{40}$/.test(input.revision),
    'Invalid GitOps SHA; leave preflight input empty or supply a full SHA, and use the resolved SHA for sync');
  const enabled = String(input.enabled ?? 'true');
  check(['true', 'false'].includes(enabled), 'sync-argocd must be true or false');
  if (enabled === 'false') return input.action === 'validate' ? 'gitops-only-validated' : 'gitops-updated';
  input = {...input, branch: input.config.targets.find(t => t.name === input.environment)?.revision || input.branch};
  input = {...input, namespace: input.namespace || input.config.argo?.namespace, root: input.root || input.config.argo?.roots?.[input.environment]};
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
  const plan = rootPlan(root, input, target);
  // Reconcile only the selected child definitions, not unrelated infrastructure in the root.
  plan.sync.resources = applications.map(app => ({group:'argoproj.io',kind:'Application',namespace:input.namespace,name:app}));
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
  const start = async (appName, sync, expectedSource) => {
    const app = await get(appName);
    const actualSource = appName === input.root ? (app.spec?.sources || app.spec?.source) : app.spec?.source;
    check(JSON.stringify(actualSource) === JSON.stringify(expectedSource), 'Application source changed before sync: ' + appName);
    check(!app.operation && app.status?.operationState?.phase !== 'Running', 'Application already has an active operation: ' + appName);
    if (appName !== input.root) check(!app.spec?.sources && app.spec?.source, 'Only single-source child Applications are supported: ' + appName);
    check(!app.spec.syncPolicy?.automated || app.spec.syncPolicy.automated.enabled === false, 'Child Application must have automatic sync disabled: ' + appName);
    const token = input.run + ':' + appName;
    await api('PATCH', prefix + appName, {
      metadata: {resourceVersion: app.metadata.resourceVersion},
      operation: {initiatedBy: {username: 'tekton-promotion'}, info: [{name: 'mofa-promotion', value: token}], sync: {...sync, prune: false}}
    });
    return {name: appName, token, sync};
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
        const correctRevision = operation.name !== input.root || (operation.sync.revisions ?
          JSON.stringify(state?.syncResult?.revisions) === JSON.stringify(operation.sync.revisions) : state?.syncResult?.revision === operation.sync.revision);
        const synced = operation.name === input.root ? true : app.status?.sync?.status === 'Synced';
        if (!(ours && state.phase === 'Succeeded' && correctRevision && synced && (!requireHealth || app.status?.health?.status === 'Healthy'))) complete = false;
      }
      if (complete) return;
      await sleep(5000);
    }
    throw Error('Timed out waiting for Argo Synced/Healthy; inspect Applications before retrying');
  };
  // App-of-apps health can depend on children; synchronize it before waiting on child health.
  await wait([await start(input.root, plan.sync, plan.snapshot)], 15 * 60 * 1000, false);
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
    operations.push(await start(child.name, {revision:child.revision}, child.source));
  }
  await wait(operations, 30 * 60 * 1000);
  return 'synced-healthy';
}
module.exports = {deploy, rootPlan};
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
