'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {updateCore} = require('../../pipelines/chart/files/backend-gitops-update.js');
const {makePlan,promote} = require('../../pipelines/chart/files/application-promotion.js');
const copy = value => JSON.parse(JSON.stringify(value));
const commit='a'.repeat(40), digest='sha256:'+'b'.repeat(64), tag='2.0.0-rc.1';
for(const scope of ['backend','frontend']) {
  const catalog=JSON.parse(fs.readFileSync('pipelines/chart/files/'+scope+'-services.json','utf8'));
  const selected=catalog.map(s=>s.name), repository='quay.example/devops';
  const definitions=Object.fromEntries(selected.map(name=>['pre-'+name,{name:'pre-'+name,project:'existing-project',destination:{namespace:'existing-namespace'},autoSync:false,overrideValues:{image:{repository:repository+'/'+name,tag:'1.0.0-rc.1'},env:{custom:'preserve'}}}]));
  const source={'argocd-applications':{applications:definitions}};
  const config={catalog,imageRepository:repository,applicationNamePrefix:'pre-',applicationNameSuffix:'',versioning:{enabled:true},initializeApplications:true,applicationDefaults:copy(definitions)};
  const record={schemaVersion:1,succeeded:true,sourceCommit:commit,selected,failed:[],notStarted:[],images:Object.fromEntries(selected.map(name=>[name,{repository:repository+'/'+name,tag,digest,image:repository+'/'+name+'@'+digest}]))};
  const missing=copy(source);delete missing['argocd-applications'].applications['pre-'+selected[0]];
  assert.throws(()=>updateCore(missing,record,config,commit,'',Object.fromEntries(selected.map(n=>[n,tag]))),/Missing GitOps application/,'Old flags/defaults must not recreate an application');
  const updated=updateCore(source,record,config,commit,'',Object.fromEntries(selected.map(n=>[n,tag])));
  const expected=copy(source);for(const app of Object.values(expected['argocd-applications'].applications))app.overrideValues.image.tag=tag;
  assert.deepEqual(updated,expected,'A build update must only change selected image tags');
  const pinned=copy(source);pinned['argocd-applications'].applications['pre-'+selected[0]].overrideValues.image.digest=digest;
  assert.throws(()=>updateCore(pinned,record,config,commit,'',Object.fromEntries(selected.map(n=>[n,tag]))),/digest override/,'An existing digest pin must never be removed');
  const targets={prod:copy(source)};
  const promotion={catalog,imageRepository:repository,sourcePrefix:'pre-',initializeApplications:true,targets:[{name:'prod',applicationPrefix:'pre-',file:'production/apps/'+scope+'.yaml'}]};
  const noTarget=copy(targets);delete noTarget.prod['argocd-applications'].applications['pre-'+selected[0]];
  assert.throws(()=>makePlan(updated,noTarget,promotion,'all'),/Missing or invalid target/,'Promotion must not synthesize a missing target');
  const plan=makePlan(updated,targets,promotion,'all');
  const result=promote(plan,updated,targets,promotion,Object.fromEntries(selected.map(n=>[n,digest])));
  assert.deepEqual(result.prod,expected,'Promotion must preserve every existing deployment setting');
}
