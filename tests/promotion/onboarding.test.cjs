'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const yaml = require('../../pipelines/chart/files/vendor/js-yaml.js');
const {prepare} = require('../../pipelines/chart/files/prepare-application-values.js');
const {updateCore} = require('../../pipelines/chart/files/backend-gitops-update.js');
const {makePlan,promote,targetConfig} = require('../../pipelines/chart/files/application-promotion.js');
const copy = value => JSON.parse(JSON.stringify(value));
const docs=JSON.parse(fs.readFileSync('/tmp/mofa-versioning-fixture.json','utf8'));
const defaults=yaml.load(fs.readFileSync('pipelines/chart/files/application-defaults.yaml','utf8'));
for(const scope of ['backend','frontend']) {
  const config=JSON.parse(docs.find(d=>d.kind==='ConfigMap'&&d.metadata.name===scope+'-promotion-code').data['promotion.json']);
  const build=JSON.parse(docs.find(d=>d.kind==='ConfigMap'&&d.metadata.name===scope+'-dispatch-config').data['config.json']);
  const source=yaml.load(fs.readFileSync('customer-transfer/backend-gitops/'+scope+'-preproduction.yaml','utf8'));
  const production=yaml.load(fs.readFileSync('customer-transfer/application-promotion/values/prod-'+scope+'.yaml','utf8'));
  const before=JSON.stringify({source,production});
  const result=prepare(source,production,config,defaults);
  assert.equal(JSON.stringify({source,production}),before,'Preparation must not mutate inputs');
  assert.deepEqual(prepare(result.preprod,result.prod,config,defaults),result,'Preparation must be idempotent');
  const blankTarget=copy(production);
  const first=config.catalog[0].name;
  blankTarget['argocd-applications'].applications['prod-'+first].overrideValues.image={tag:undefined};
  const repaired=prepare(source,blankTarget,config,defaults);
  assert.equal(repaired.prod['argocd-applications'].applications['prod-'+first].overrideValues.image.tag,'initial');
  const apps=result.preprod['argocd-applications'].applications;
  for(const service of config.catalog) {
    assert.equal(apps['pre-'+service.name].overrideValues.image.repository,config.imageRepository+'/'+service.name);
    assert.equal(result.prod['argocd-applications'].applications['prod-'+service.name].autoSync,false);
    const old=source['argocd-applications'].applications['pre-'+service.name];
    if(old)assert.equal(apps['pre-'+service.name].overrideValues.image.tag,old.overrideValues.image.tag,'Existing tags must be retained');
  }
  const selected=config.catalog.map(s=>s.name);
  const commit='a'.repeat(40), digest='sha256:'+'b'.repeat(64), tag='9.0.0-rc.1';
  const record={schemaVersion:1,succeeded:true,sourceCommit:commit,selected,failed:[],notStarted:[],images:Object.fromEntries(selected.map(name=>[name,{repository:config.imageRepository+'/'+name,tag,digest,image:config.imageRepository+'/'+name+'@'+digest}]))};
  const missing=copy(source);delete missing['argocd-applications'].applications['pre-'+selected[0]];
  const updated=updateCore(missing,record,{...build,applicationDefaults:defaults},commit,'',Object.fromEntries(selected.map(name=>[name,tag])));
  assert.equal(Object.keys(updated['argocd-applications'].applications).filter(k=>selected.some(n=>k==='pre-'+n)).length,selected.length);
  for(const name of selected)assert.equal(updated['argocd-applications'].applications['pre-'+name].overrideValues.image.tag,tag);
  assert.throws(()=>updateCore(missing,{...record,succeeded:false},{...build,applicationDefaults:defaults},commit),/successful/);
  const targets={prod:{'argocd-applications':{applications:{}}}};
  const prodConfig=targetConfig(config,'prod');
  const plan=makePlan(updated,targets,prodConfig,selected.join(','));
  const promoted=promote(plan,updated,targets,prodConfig,Object.fromEntries(selected.map(n=>[n,digest])));
  assert.equal(Object.keys(targets.prod['argocd-applications'].applications).length,0,'Planning must not mutate target');
  for(const name of selected)assert.equal(promoted.prod['argocd-applications'].applications['prod-'+name].overrideValues.image.tag,tag);
  assert.throws(()=>promote(plan,updated,targets,prodConfig,{}),/Missing verified/);
}
module.exports=(async()=>{
  const {buildMissing}=require('../../pipelines/chart/files/prepare-application-values.js');
  const config={catalog:[{name:'payment-service'},{name:'acl-service'}],sourcePrefix:'pre-'};
  const document={'argocd-applications':{applications:{'pre-payment-service':{overrideValues:{image:{tag:'initial'}}},'pre-acl-service':{overrideValues:{image:{tag:'1.0.0-rc.2'}}}}}};
  const input={scope:'backend',namespace:'devops',uid:'12345678-1234-1234-1234-123456789abc',serviceAccount:'pipeline',services:'all'};
  const child='backend-build-fanout-abcd';
  for(const failed of [false,true]) {
    const calls=[];let created;
    const api=async(method,path,body)=>{
      calls.push({method,path,body});
      if(method==='POST'){created=copy(body);return created;}
      if(path.endsWith('/'+child))return {spec:{pipelineRef:{name:'application-backend-build-fanout'}},status:{conditions:[{type:'Succeeded',status:failed?'False':'True'}]}};
      return {...created,status:{conditions:[{type:'Succeeded',status:'True'}],results:[{name:'build-pipeline-run',value:child}]}};
    };
    if(failed)await assert.rejects(buildMissing(api,document,config,input,async()=>{},()=>0),/build failed/);
    else assert.deepEqual(await buildMissing(api,document,config,input,async()=>{},()=>0),['payment-service']);
    assert.equal(calls[0].body.spec.params[0].value,'payment-service','Only placeholder services may be rebuilt');
    assert.equal(calls[0].body.spec.pipelineRef.name,'application-backend-build','Reuse the supported build launcher');
    assert(calls.some(c=>c.path.endsWith('/'+child)),'Launcher success alone must not pass preparation');
  }
  assert.deepEqual(await buildMissing(()=>{throw Error('No API call expected');},document,config,{...input,services:'acl-service'},async()=>{},()=>0),[]);
  const running=async(method,path,body)=>method==='POST'?copy(body):{};
  let clock=0;
  await assert.rejects(buildMissing(running,document,config,input,async ms=>{clock+=ms;},()=>clock),/still running/);
  const conflict=async(method)=>{if(method==='POST'){const e=Error('exists');e.status=409;throw e;}return {};};
  await assert.rejects(buildMissing(conflict,document,config,input,async()=>{},()=>0),/different inputs/);
})();
