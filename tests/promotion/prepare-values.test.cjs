'use strict';
const assert = require('node:assert/strict');
const {prepareValues} = require('../../pipelines/chart/files/promotion-prepare-values.js');
const source = {'argocd-applications':{applications:{'pre-acl-service':{
  name:'pre-acl-service',autoSync:false,destination:{namespace:'approved-existing-namespace'},
  overrideValues:{image:{repository:'quay.example/acl',tag:'1.0.0-rc.1'},route:{host:'existing.example'},envFrom:{secrets:[{name:'existing-secret'}]}}
}}}};
for(const prefix of ['prod-','dr-']) {
  const before=JSON.stringify(source);
  const output=prepareValues(source,'pre-',prefix);
  assert.equal(JSON.stringify(source),before);
  assert.deepEqual(Object.keys(output['argocd-applications'].applications),[prefix+'acl-service']);
  const app=output['argocd-applications'].applications[prefix+'acl-service'];
  assert.equal(app.name,prefix+'acl-service');
  assert.deepEqual(app.overrideValues,source['argocd-applications'].applications['pre-acl-service'].overrideValues);
  assert.deepEqual(app.destination,source['argocd-applications'].applications['pre-acl-service'].destination);
  assert.deepEqual(prepareValues(output,'pre-',prefix),output);
}
const collision=JSON.parse(JSON.stringify(source));
collision['argocd-applications'].applications['prod-acl-service']={};
assert.throws(()=>prepareValues(collision,'pre-','prod-'),/Both old and new/);
assert.throws(()=>prepareValues(source,'pre-','pre-'),/distinct/);
const custom=JSON.parse(JSON.stringify(source));custom['argocd-applications'].applications['pre-acl-service'].name='custom-name';
assert.throws(()=>prepareValues(custom,'pre-','prod-'),/Custom/);
