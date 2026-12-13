'use strict';

function check(ok, message) { if (!ok) throw new Error(message); }
function makeFanoutRun(template, config, selected, commit, revision, dispatcher, inputs = {}) {
  check(['backend', 'frontend'].includes(config.scope), 'Invalid build scope');
  check(template.metadata?.name === config.fanoutPipeline, 'Unexpected fanout template');
  const sourceUrl = inputs.sourceUrl ?? config.sourceUrl;
  const environment = inputs.env ?? config.env ?? 'dev';
  const imageTag = inputs.imageTag ?? '';
  const versioned = config.versioning?.enabled === true;
  check(!versioned || imageTag === '', 'Automatic versioning does not accept image-tag overrides');
  check(!versioned || sourceUrl === config.sourceUrl, 'Automatic versioning requires the configured source repository');
  check(typeof sourceUrl === 'string' && /^https:\/\/[A-Za-z0-9.-]+(?::[0-9]+)?\/[A-Za-z0-9._~%/-]+$/.test(sourceUrl), 'Invalid HTTPS source-url');
  check(typeof environment === 'string' && /^[A-Za-z0-9][A-Za-z0-9_-]{0,62}$/.test(environment), 'Invalid env');
  check(typeof imageTag === 'string' && (imageTag === '' || (imageTag.length <= 128 && /^[A-Za-z0-9_]/.test(imageTag) && !/[^A-Za-z0-9_.-]/.test(imageTag))), 'Invalid image-tag');
  check(typeof commit === 'string' && /^[a-f0-9]{40}$/.test(commit), 'Expected full source SHA');
  check(typeof revision === 'string' && /^[A-Za-z0-9_./-]+$/.test(revision) && !revision.startsWith('-'), 'Invalid source branch');
  check(Array.isArray(selected) && selected.length > 0 && new Set(selected).size === selected.length, 'Select at least one unique service');
  check(typeof dispatcher.metadata?.uid === 'string' && /^[a-f0-9-]+$/.test(dispatcher.metadata.uid), 'Invalid dispatcher identity');
  check(dispatcher.metadata.namespace === template.metadata.namespace, 'Namespace mismatch');
  selected.forEach(name => check(config.catalog.some(s => s.name === name), 'Unknown or disabled service: ' + name));
  let spec = JSON.parse(JSON.stringify(template.spec));
  const stages = config.testsEnabled === false ?
    ['clone', 'build', 'scan', 'gate', 'sign'] : ['clone', 'test', 'build', 'scan', 'gate', 'sign'];
  const names = new Set(['resolve-source', 'update-gitops']);
  if (versioned) { names.add('reserve-versions'); names.add('record-versions'); }
  for (const name of selected) {
    for (const stage of stages) {
      const taskName = stage + '-' + name;
      check(spec.tasks.some(t => t.name === taskName), 'Missing working fanout stage: ' + taskName);
      names.add(taskName);
    }
  }
  // Optional SAST stages must survive selected-service graph pruning.
  for (const name of selected) {
    if (spec.tasks.some(t => t.name === 'coverity-' + name)) names.add('coverity-' + name);
  }
  spec.tasks = spec.tasks.filter(t => names.has(t.name));
  check(spec.tasks.some(t => t.name === 'resolve-source'), 'Missing source resolution');
  const update = spec.tasks.find(t => t.name === 'update-gitops');
  check(update?.taskRef?.name === config.scope + '-gitops-update', 'GitOps must be part of the fanout template');
  const images = Object.fromEntries(selected.map(name => {
    const repository = config.imageRepository + '/' + name;
    const digest = '$(tasks.build-' + name + '.results.image-digest)';
    return [name, {repository, tag: versioned ? '$(tasks.reserve-versions.results.tag-' + name + ')' : '$(tasks.resolve-source.results.tag)', digest, image: repository + '@' + digest}];
  }));
  update.runAfter = selected.map(name => 'sign-' + name);
  update.params = [
    {name: 'source-commit', value: '$(tasks.resolve-source.results.commit)'},
    {name: 'image-tag', value: '$(params.image-tag)'},
    {name: 'release-json', value: JSON.stringify({schemaVersion: 1, succeeded: true,
      sourceCommit: '$(tasks.resolve-source.results.commit)', selected, images, failed: [], notStarted: []})}
  ];
  if (versioned) {
    check(spec.tasks.find(t => t.name === 'reserve-versions')?.taskRef?.name === config.scope + '-version-reserve', 'Missing version reservation');
    update.params.push({name: 'version-tags-json', value: '$(tasks.reserve-versions.results.tags-json)'});
    const complete = spec.tasks.find(t => t.name === 'record-versions');
    check(complete?.taskRef?.name === config.scope + '-version-complete', 'Missing version finalization');
    complete.params.find(p => p.name === 'release-json').value = update.params.find(p => p.name === 'release-json').value;
  }
  const workspaceNames = new Set(['git-credentials', 'registry-auth', ...(config.npmAuth ? ['npm-auth'] : []),
    ...selected.map(name => 'source-' + name)]);
  spec.workspaces = spec.workspaces.filter(w => workspaceNames.has(w.name));
  check(spec.workspaces.length === workspaceNames.size, 'Missing fanout workspace');
  spec.results = (spec.results || []).filter(result => {
    const references = JSON.stringify(result).matchAll(/\$\(tasks\.([^.]+)\.results\.[^)]+\)/g);
    return [...references].every(match => names.has(match[1]));
  });
  const values = {services: selected.join(','), 'source-url': sourceUrl, 'source-revision': revision, env: environment, 'source-commit': commit, 'image-tag': imageTag};
  spec.params = Object.entries(values).map(([name, value]) => ({name, type: 'string', default: value}));
  // The chosen lanes are immutable; reject a services edit that no longer matches them.
  const sourceTask = spec.tasks.find(t => t.name === 'resolve-source');
  sourceTask.params = sourceTask.params.filter(p => !['services', 'expected-services', 'url', 'env'].includes(p.name));
  sourceTask.params.push({name: 'services', value: '$(params.services)'}, {name: 'expected-services', value: selected.join(',')},
    {name: 'url', value: '$(params.source-url)'}, {name: 'env', value: '$(params.env)'});
  spec = JSON.parse(JSON.stringify(spec).replaceAll('resolve-source', 'dispatch-service-selection'));
  const bindings = [
    {name: 'git-credentials', secret: {secretName: 'git-credentials'}},
    {name: 'registry-auth', secret: {secretName: 'registry-auth'}},
    ...(config.npmAuth ? [{name: 'npm-auth', secret: {secretName: 'npm-auth'}}] : []),
    ...selected.map(service => ({name: 'source-' + service, volumeClaimTemplate: {
      metadata: {labels: {pipeline: config.scope + '-build-fanout', service}},
      spec: {accessModes: ['ReadWriteOnce'], resources: {requests: {storage: config.workspaceSize}}}
    }}))
  ];
  return {apiVersion: 'tekton.dev/v1', kind: 'PipelineRun', metadata: {
    name: config.scope + '-build-fanout-' + dispatcher.metadata.uid.replaceAll('-', '').slice(0, 16),
    namespace: dispatcher.metadata.namespace,
    labels: {'app.kubernetes.io/component': config.scope, 'app.kubernetes.io/part-of': 'application-build',
      'tekton.dev/pipeline': config.fanoutPipeline, 'customer.mofa.gov.sa/dispatch-uid': dispatcher.metadata.uid},
    annotations: {'customer.mofa.gov.sa/source-commit': commit, 'customer.mofa.gov.sa/services': JSON.stringify(selected),
      'customer.mofa.gov.sa/dispatcher': dispatcher.metadata.name}
    // No ownership by the short-lived launch TaskRun: pruning it must not delete a running build.
  }, spec: {pipelineSpec: spec, taskRunTemplate: {serviceAccountName: config.buildServiceAccount},
    timeouts: {pipeline: '4h0m0s', tasks: '3h50m0s'},
    params: Object.entries(values).map(([name, value]) => ({name, value})),
    workspaces: bindings}};
}

async function launchFanout(api, config, selected, commit, revision, dispatcher, inputs = {}) {
  if (selected.length === 0) return null;
  const prefix = '/apis/tekton.dev/v1/namespaces/' + dispatcher.metadata.namespace;
  const template = await api('GET', prefix + '/pipelines/' + config.fanoutPipeline);
  const run = makeFanoutRun(template, config, selected, commit, revision, dispatcher, inputs);
  try { return await api('POST', prefix + '/pipelineruns', run); }
  catch (error) {
    if (error.status !== 409) throw error;
    const existing = await api('GET', prefix + '/pipelineruns/' + run.metadata.name);
    check(existing.metadata.labels?.['customer.mofa.gov.sa/dispatch-uid'] === dispatcher.metadata.uid &&
      existing.metadata.annotations?.['customer.mofa.gov.sa/source-commit'] === commit &&
      existing.metadata.annotations?.['customer.mofa.gov.sa/services'] === JSON.stringify(selected), 'Existing fanout run differs; refusing to reuse it');
    const actual = Object.fromEntries((existing.spec.params || []).map(p => [p.name, p.value]));
    check(run.spec.params.every(p => actual[p.name] === p.value), 'Existing fanout inputs differ');
    return existing;
  }
}
module.exports = {makeFanoutRun, launchFanout};

if (require.main === module) {
  (async () => {
    const fs = require('node:fs');
    const {selectServices, selectDiff, kubeClient} = require('/config/backend-dispatch.js');
    const config = JSON.parse(fs.readFileSync('/config/config.json', 'utf8'));
    const commit = fs.readFileSync('/work/commit', 'utf8');
    await require('/config/azure-pr-check.js').verifyFromEnv(config, fs, commit);
    const paths = process.env.MODE === 'manual' ? [] : fs.readFileSync('/work/changed', 'utf8').split('\0').filter(Boolean);
    const fallback = fs.existsSync('/work/all-services');
    const selected = process.env.MODE === 'manual' ? selectServices(process.env.SERVICES, config.catalog) :
      selectDiff(paths, config.catalog, fallback, config.sharedPaths);
    console.log('Selection mode: ' + process.env.MODE);
    if (process.env.MODE !== 'manual') {
      console.log('Changed files:\n' + (paths.join('\n') || '(none)'));
      if (fallback) console.log('Merge-base history unavailable; selecting all enabled services.');
    }
    console.log('Selected services: ' + (selected.join(',') || '(none)'));
    const api = kubeClient(fs, require('node:https'));
    const dispatcher = {metadata: {name: process.env.DISPATCHER_NAME, uid: process.env.DISPATCHER_UID, namespace: process.env.NAMESPACE}};
    const run = await launchFanout(api, config, selected, commit, process.env.REVISION, dispatcher,
      {sourceUrl: process.env.SOURCE_URL, env: process.env.BUILD_ENV, imageTag: process.env.IMAGE_TAG});
    fs.writeFileSync('/tekton/results/services', JSON.stringify(selected));
    fs.writeFileSync('/tekton/results/commit', commit);
    fs.writeFileSync('/tekton/results/pipeline-run', run ? run.metadata.name : 'none');
    console.log(run ? 'Build PipelineRun: ' + run.metadata.name : 'No changed services; no build PipelineRun created.');
  })().catch(error => { console.error(error.message); process.exitCode = 1; });
}
