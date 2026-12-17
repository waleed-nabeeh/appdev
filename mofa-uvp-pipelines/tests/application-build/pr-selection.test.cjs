'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const yaml = require('../../pipelines/chart/files/vendor/js-yaml.js');
const {selectDiff} = require('../../pipelines/chart/files/backend-dispatch.js');
const {makeFanoutRun} = require('../../pipelines/chart/files/build-fanout-dispatch.js');
const {verifyPullRequest, azureReader, verifyFromEnv} = require('../../pipelines/chart/files/azure-pr-check.js');
const docs = [];
yaml.loadAll(require('node:child_process').execFileSync('helm', ['template', 'release-pipeline', 'pipelines/chart', '-n', 'devops', '-f', 'config/application-build/values.yaml', '--set', 'releaseLifecycle.triggers.credentials.create=false'], {encoding: 'utf8', maxBuffer: 8 * 1024 * 1024}), d => {if(d) docs.push(d);});
const get = (kind, name) => docs.find(d => d.kind === kind && d.metadata.name === name);
for (const scope of ['backend', 'frontend']) {
  const config = JSON.parse(get('ConfigMap', scope + '-dispatch-config').data['config.json']);
  const all = config.catalog.map(s => s.name);
  for (const prefix of config.sharedPaths) {
    assert.deepEqual(selectDiff([prefix + '/changed.file'], config.catalog, false, config.sharedPaths), all);
    assert.deepEqual(selectDiff([prefix], config.catalog, false, config.sharedPaths), all);
  }
  const pair = config.catalog.slice(0,2);
  const paths = pair.map(s => s.paths[0] + 'changed.file');
  const selected = selectDiff([...paths, paths[0]], config.catalog, false, config.sharedPaths);
  assert.deepEqual(selected, pair.map(s=>s.name));
  const run = makeFanoutRun(get('Pipeline', config.fanoutPipeline), config, selected, 'a'.repeat(40), 'test', {metadata:{namespace:'devops',uid:'12345678-1234-1234-1234-123456789abc',name:'test'}});
  const update = run.spec.pipelineSpec.tasks.find(t=>t.name==='update-gitops');
  assert.deepEqual(update.runAfter, selected.map(s=>'sign-'+s));
  const record = JSON.parse(update.params.find(p=>p.name==='release-json').value);
  assert.deepEqual(record.selected, selected);
  assert.deepEqual(Object.keys(record.images), selected);
  const task = get('Task',scope+'-build-dispatch');
  const create = task.spec.steps.find(s=>s.name==='create-fanout');
  assert(create.volumeMounts.some(m=>m.name==='default-git-credentials' && m.mountPath==='/credentials/git' && m.readOnly===true));
  assert(create.env.some(e=>e.name==='PR_CREDENTIALS_PATH' && e.value==='$(workspaces.git-credentials.path)'));
  assert(create.env.some(e=>e.name==='PR_ID' && e.value==='$(params.pr-id)'));
  const launcher = get('Pipeline','application-'+scope+'-build');
  assert(launcher.spec.params.some(p=>p.name==='pr-id'));
  const event = get('TriggerTemplate',scope+'-azure-pr');
  assert(event.spec.resourcetemplates[0].spec.params.some(p=>p.name==='pr-id' && p.value==='$(tt.params.pr-id)'));
}
module.exports = (async()=>{
  const expected = {id:'7',repository:'https://azure.example/Org/Project/_git/backend',source:'refs/heads/feature',target:'refs/heads/test',commit:'a'.repeat(40),targetCommit:'b'.repeat(40)};
  const clean = {pullRequestId:7,repository:{remoteUrl:expected.repository},sourceRefName:expected.source,targetRefName:expected.target,status:'active',mergeStatus:'succeeded',lastMergeSourceCommit:{commitId:expected.commit},lastMergeTargetCommit:{commitId:expected.targetCommit}};
  const verify = pr => verifyPullRequest(async()=>pr,expected,async()=>{});
  await verify(clean);
  const keys = ['MODE','PR_ID','PR_REVISION','PR_TARGET_COMMIT','PR_CREDENTIALS_PATH'];
  const previous = Object.fromEntries(keys.map(k=>[k,process.env[k]]));
  try {
    Object.assign(process.env,{MODE:'diff',PR_ID:'7',PR_REVISION:'feature',PR_TARGET_COMMIT:expected.targetCommit});
    for (const path of ['', '/workspaces/git-credentials']) {
      process.env.PR_CREDENTIALS_PATH = path;
      let readPath;
      await assert.rejects(verifyFromEnv({sourceUrl:expected.repository,targetBranch:'test'}, {
        readFileSync(p) {readPath=p;if(p.startsWith('/work/home'))throw Error('EACCES');return '';}
      },expected.commit), /No matching/);
      assert.equal(readPath,(path || '/credentials/git')+'/.git-credentials');
    }
    process.env.MODE='manual';
    await verifyFromEnv({}, {readFileSync(){throw Error('Manual build must not read PR credentials');}}, expected.commit);
  } finally {
    for(const k of keys) {if(previous[k]===undefined)delete process.env[k];else process.env[k]=previous[k];}
  }
  // Exercise the HTTP adapter without network access or real credentials.
  const {EventEmitter} = require('node:events');
  for (const status of [200, 401, 403, 302]) {
    let requested;
    const https = {get(url, options, callback) {
      requested = {url, options};
      const request = new EventEmitter();
      request.setTimeout = () => {};
      queueMicrotask(() => {
        const response = new EventEmitter(); response.statusCode = status; callback(response);
        response.emit('data', JSON.stringify(clean)); response.emit('end');
      });
      return request;
    }};
    const read = azureReader(expected.repository, expected.id, 'https://user:fake@azure.example/Org', https);
    if (status === 200) assert.deepEqual(await read(),clean);
    else await assert.rejects(read(), new RegExp(String(status)));
    assert.equal(requested.url.pathname,'/Org/Project/_apis/git/repositories/backend/pullrequests/7');
    assert.equal(requested.url.searchParams.get('api-version'),'6.0');
    assert.equal(requested.options.headers.Authorization,'Basic '+Buffer.from('user:fake').toString('base64'));
  }
  for(const changes of [{mergeStatus:'conflicts'},{mergeStatus:'failure'},{mergeStatus:'rejectedByPolicy'},{status:'completed'},{status:'abandoned'},{sourceRefName:'refs/heads/other'},{targetRefName:'refs/heads/main'},{lastMergeSourceCommit:{commitId:'c'.repeat(40)}},{lastMergeTargetCommit:{commitId:'c'.repeat(40)}},{forkSource:{}},{pullRequestId:8},{repository:{remoteUrl:'https://other.example/repo'}}]) {
    await assert.rejects(verify({...clean,...changes}));
  }
  let reads=0, waits=0;
  await verifyPullRequest(async()=> ++reads<3 ? {...clean,mergeStatus:'queued'} : clean,expected,async()=>{waits++;});
  assert.equal(reads,3);assert.equal(waits,2);
  reads=0;waits=0;
  await assert.rejects(verifyPullRequest(async()=>{reads++;return {...clean,mergeStatus:'notSet'};},expected,async()=>{waits++;}),/pending/);
  assert.equal(reads,7);assert.equal(waits,6);
  await assert.rejects(verifyPullRequest(async()=>{throw Error('HTTP 401');},expected,async()=>{}),/401/);
  // A resolved conflict is allowed on a fresh update; the original conflicted check cannot launch.
  await assert.rejects(verify({...clean,mergeStatus:'conflicts'}));
  await verify(clean);
  assert.throws(()=>azureReader(expected.repository,'7','https://user:fake@unrelated.example/',{}),/No matching/);
  assert.throws(()=>azureReader('http://azure.example/Org/Project/_git/backend','7','',{}),/Invalid/);
})();
