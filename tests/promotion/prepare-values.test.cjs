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

// Validate assumptions against every checked-in preprod application, not just a toy service.
const fs = require('node:fs');
const yaml = require('../../pipelines/chart/files/vendor/js-yaml.js');
const settings = yaml.load(fs.readFileSync('customer-transfer/application-build/values.yaml','utf8')).applicationPromotion;
for (const scope of ['backend','frontend']) {
  const baseline = yaml.load(fs.readFileSync('customer-transfer/backend-gitops/'+scope+'-preproduction.yaml','utf8'));
  for (const environment of ['prod','dr']) {
    const mapping = settings.environmentMappings[environment];
    const result = prepareValues(baseline,'pre-',environment+'-',mapping);
    assert.deepEqual(prepareValues(result,'pre-',environment+'-',mapping),result);
    for (const [key, app] of Object.entries(result['argocd-applications'].applications)) {
      const original = baseline['argocd-applications'].applications['pre-'+key.slice((environment+'-').length)];
      assert.equal(app.project,mapping.project);
      assert.equal(app.destination.name,environment);
      assert.equal(app.destination.namespace,environment+'-'+scope);
      assert.equal(app.autoSync,false);
      assert.equal(app.overrideValues.route.host.endsWith('.'+mapping.routeDomain),true);
      assert.equal(app.overrideValues.route.host.includes('-dev.'),false);
      assert.deepEqual(app.overrideValues.image,original.overrideValues.image);
      assert.deepEqual(app.overrideValues.resources,original.overrideValues.resources);
      assert.deepEqual(app.overrideValues.workload,original.overrideValues.workload);
      if(scope==='backend') {
        assert.equal(app.overrideValues.env.plain.ASPNETCORE_ENVIRONMENT,'Production');
        assert.equal(app.overrideValues.env.plain.DOTNET_ENVIRONMENT,'Production');
        assert(app.overrideValues.envFrom.secrets.every(s=>s.name.endsWith('-'+environment+'-external')));
        assert(app.overrideValues.extraVolumes.every(v=>v.secret.secretName.endsWith('-'+environment+'-appsettings')));
        const volumeNames=app.overrideValues.extraVolumes.map(v=>v.name);
        for(const mount of app.overrideValues.extraVolumeMounts) {
          assert(volumeNames.includes(mount.name));
          assert(!mount.mountPath.includes('.pre.'));
          assert(['appsettings.Production.json','appsettings.json'].includes(mount.subPath));
        }
      }
    }
  }
}
