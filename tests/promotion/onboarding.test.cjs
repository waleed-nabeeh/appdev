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
