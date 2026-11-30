'use strict';
const assert = require('node:assert/strict');
const {deploy} = require('../../pipelines/chart/files/promotion-argocd.js');
const repository = 'https://azure.example/Org/Project/_git/charts';
const config = {environmentFiles:{prod:['app-chart/prod-backend.yaml','app-chart/prod-frontend.yaml'],dr:['app-chart/dr-backend.yaml','app-chart/dr-frontend.yaml']},catalog:[{name:'acl-service'}],imageRepository:'quay.example/devops',targets:[
  {name:'prod',file:'app-chart/prod-backend.yaml',applicationPrefix:'prod-'},
  {name:'dr',file:'app-chart/dr-backend.yaml',applicationPrefix:'dr-'}]};
function fixture(environment, options = {}) {
  const child = environment + '-acl-service';
  const input = {action:'sync',environment,namespace:'openshift-gitops',root:environment+'-root',services:'acl-service',
    applications:child,revision:'a'.repeat(40),repository,branch:'dev',run:'task-1234',config,
    images:'acl-service=1.0.0-rc.1'};
  const root = {metadata:{resourceVersion:'1'},spec:{source:{repoURL:repository,targetRevision:'dev',path:'app-chart',helm:{valueFiles:[environment+'-backend.yaml']}}}};
  const app = {metadata:{resourceVersion:'1'},spec:{source:{chart:'app-chart',targetRevision:'1.0.0',helm:{valuesObject:{image:{repository:'quay.example/devops/acl-service',tag:options.wrongImage?'wrong':'1.0.0-rc.1'}}}}}};
  if (options.multi) {
    const chartSource = {repoURL:'https://azure.example/Org/Project/_git/argocd',targetRevision:environment==='prod'?'production':'dr',path:environment==='prod'?'production':'dr',helm:{valueFiles:['apps/global.yaml','$promotion/app-chart/'+environment+'-backend.yaml']}};
    root.spec = {sources:[chartSource,{repoURL:repository,targetRevision:'dev',ref:'promotion'}]};
    root.status = {sync:{revisions:['b'.repeat(40),'c'.repeat(40)]}};
    input.config = {...config, argo:{namespace:input.namespace,roots:{[environment]:input.root},rootSources:{[environment]:{repository:chartSource.repoURL,revision:chartSource.targetRevision,path:chartSource.path}}}};
  }
  if (options.busy) root.operation = {sync:{}};
  const docs = {[input.root]:root,[child]:app};
  const patches=[]; let clock=0;
  const api = async (method,path,body) => {
    if (method==='POST') return {status:{allowed:!options.denied}};
    const name = path.split('/').at(-1);
    assert(docs[name], 'Unexpected Application access: '+name);
    if (method==='GET') return JSON.parse(JSON.stringify(docs[name]));
    assert.equal(method,'PATCH');assert.equal(body.metadata.resourceVersion,'1');
    patches.push({name,body});
    docs[name].status={operationState:{phase:options.failed?'Failed':options.hang?'Running':'Succeeded',operation:body.operation,syncResult:{revision:body.operation.sync.revision,revisions:body.operation.sync.revisions}},sync:{status:'Synced'},health:{status:'Healthy'}};
    return docs[name];
  };
  return {input,docs,patches,run: overrides=>deploy(api,{...input,...overrides},async ms=>{clock+=ms;},()=>clock)};
}
module.exports=(async()=>{
  const noApi = () => {throw Error('GitOps-only mode must not access Argo or Kubernetes APIs');};
  for (const action of ['validate', 'sync']) {
    const status = await deploy(noApi, {enabled:'false',action,environment:'prod',revision:'a'.repeat(40)}, async()=>{}, ()=>0);
    assert.equal(status,action==='validate'?'gitops-only-validated':'gitops-updated');
  }
  assert.equal(await deploy(noApi,{enabled:'false',action:'validate',environment:'prod',revision:''},async()=>{},()=>0),'gitops-only-validated');
  await assert.rejects(deploy(noApi,{enabled:'invalid',action:'sync',environment:'prod',revision:'a'.repeat(40)},async()=>{},()=>0),/true or false/);
  await assert.rejects(deploy(noApi,{enabled:'false',action:'sync',environment:'prod',revision:''},async()=>{},()=>0),/Invalid GitOps SHA/);

  for(const environment of ['prod','dr']) {
    const f=fixture(environment);
    assert.equal(await f.run({action:'validate',revision:''}),'validated');assert.equal(f.patches.length,0);
    assert.equal(await f.run(),'synced-healthy');
    assert.deepEqual(f.patches.map(p=>p.name),[environment+'-root',environment+'-acl-service']);
    assert.equal(f.patches[0].body.operation.sync.revision,'a'.repeat(40));
    assert.equal(f.patches[1].body.operation.sync.revision,'1.0.0');
    assert(f.patches.every(p=>p.body.operation.sync.prune===false));
    assert.deepEqual(f.patches[0].body.operation.sync.resources,[{group:'argoproj.io',kind:'Application',namespace:'openshift-gitops',name:environment+'-acl-service'}]);
  }
  for (const environment of ['prod','dr']) {
    const cross = fixture(environment);
    const branch = environment === 'prod' ? 'production' : 'dr';
    cross.docs[environment+'-root'].spec.source.targetRevision = branch;
    const configured = {...config, targets:config.targets.map(t=>({...t,revision:t.name==='prod'?'production':'dr'}))};
    assert.equal(await cross.run({config:configured,branch:'pre-production'}),'synced-healthy', 'Sync must use selected target branch, not source branch');
  }
  for (const environment of ['prod','dr']) {
    const multi=fixture(environment,{multi:true});
    assert.equal(await multi.run({action:'validate',namespace:'',root:'',revision:''}),'validated');
    assert.equal(await multi.run({namespace:'',root:''}),'synced-healthy');
    assert.deepEqual(multi.patches[0].body.operation.sync.revisions,['b'.repeat(40),'a'.repeat(40)]);
    assert(!multi.patches[0].body.operation.sync.revision);
    assert.equal(multi.patches[1].body.operation.sync.revision,'1.0.0');
  }
  const reversed=fixture('prod',{multi:true});
  reversed.docs['prod-root'].spec.sources.reverse();reversed.docs['prod-root'].status.sync.revisions.reverse();
  assert.equal(await reversed.run(),'synced-healthy');
  assert.deepEqual(reversed.patches[0].body.operation.sync.revisions,['a'.repeat(40),'b'.repeat(40)]);
  const missingExternal=fixture('prod',{multi:true});missingExternal.docs['prod-root'].spec.sources[0].helm.valueFiles=['apps/core-apps.yaml'];
  await assert.rejects(missingExternal.run(),/does not load/);assert.equal(missingExternal.patches.length,0);
  const mixedScope=fixture('prod',{multi:true});mixedScope.docs['prod-root'].spec.sources[0].helm.valueFiles.push('$promotion/app-chart/dr-frontend.yaml');
  await assert.rejects(mixedScope.run(),/other environment/);assert.equal(mixedScope.patches.length,0);
  const wrongValuesRepo=fixture('prod',{multi:true});wrongValuesRepo.docs['prod-root'].spec.sources[1].repoURL='https://wrong.example/repo';
  await assert.rejects(wrongValuesRepo.run(),/external values source/);
  const unresolved=fixture('prod',{multi:true});delete unresolved.docs['prod-root'].status;
  await assert.rejects(unresolved.run(),/resolve its chart Git revision/);
  const wrongChart=fixture('prod',{multi:true});wrongChart.docs['prod-root'].spec.sources[0].path='test';
  await assert.rejects(wrongChart.run(),/chart source differs/);
  for(const [options,pattern] of [[{denied:true},/needs get/],[{busy:true},/active operation/],[{wrongImage:true},/differs from promoted/],[{failed:true},/synchronization failed/],[{hang:true},/Timed out/]]) {
    const f=fixture('prod',options);await assert.rejects(f.run(),pattern);
    if(options.denied||options.busy)assert.equal(f.patches.length,0);
    if(options.wrongImage)assert.equal(f.patches.length,1);
  }
  const missing=fixture('prod');await assert.rejects(missing.run({namespace:''}),/Provide argo/);
  await assert.rejects(missing.run({revision:''}),/Invalid GitOps SHA/);
  const wrongRoot=fixture('prod');wrongRoot.docs['prod-root'].spec.source.helm.valueFiles=['dr-backend.yaml'];
  await assert.rejects(wrongRoot.run(),/does not load/);assert.equal(wrongRoot.patches.length,0);
  const sharedRoot=fixture('prod');sharedRoot.docs['prod-root'].spec.source.helm.valueFiles.push('dr-backend.yaml');
  await assert.rejects(sharedRoot.run(),/other environment/);
  const auto=fixture('prod');auto.docs['prod-root'].spec.syncPolicy={automated:{}};
  await assert.rejects(auto.run(),/automatic sync disabled/);
})();
