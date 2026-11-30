'use strict';
const copy = value => JSON.parse(JSON.stringify(value));
function check(ok, message) { if (!ok) throw Error(message); }
function prepare(source, production, config, defaults) {
  const preprod = copy(source), prod = copy(production);
  const apps = document => {
    const values = document?.['argocd-applications']?.applications;
    check(values && typeof values === 'object' && !Array.isArray(values), 'Expected argocd-applications.applications');
    return values;
  };
  const from = apps(preprod), to = apps(prod);
  const target = config.targets.find(t => t.name === 'prod');
  check(target && config.environmentMappings?.prod, 'Missing PROD application mapping');
  for (const service of config.catalog) {
    const name = service.name, sourceKey = config.sourcePrefix + name, targetKey = target.applicationPrefix + name;
    if (!from[sourceKey]) {
      check(defaults[sourceKey], 'No reviewed application default: ' + sourceKey);
      from[sourceKey] = copy(defaults[sourceKey]);
    }
    const sourceApp = from[sourceKey];
    check(!sourceApp.name || sourceApp.name === sourceKey, 'Custom preprod Application name: ' + sourceKey);
    sourceApp.overrideValues ||= {};
    const image = sourceApp.overrideValues.image ||= {};
    image.repository = config.imageRepository + '/' + name;
    if (typeof image.tag !== 'string' || !image.tag) image.tag = 'initial';
    // Preserve existing digest pins: they require a successful build before promotion.
    if (!to[targetKey]) {
      const app = copy(sourceApp); app.name = targetKey; app.autoSync = false;
      to[targetKey] = require('./promotion-prepare-values.js').mapEnvironment(app, config.environmentMappings.prod);
    } else {
      const app = to[targetKey];
      check(!app.name || app.name === targetKey, 'Custom PROD Application name: ' + targetKey);
      app.overrideValues ||= {};
      app.overrideValues.image ||= {};
      app.overrideValues.image.repository = image.repository;
      if (typeof app.overrideValues.image.tag !== 'string' || !app.overrideValues.image.tag) app.overrideValues.image.tag = 'initial';
    }
  }
  return {preprod, prod};
}
module.exports = {prepare};
if (require.main === module) {
  const fs = require('node:fs'), path = require('node:path'), yaml = require('/config/js-yaml.js');
  const config = JSON.parse(fs.readFileSync('/config/promotion.json','utf8'));
  const filename = (root, relative) => {
    check(relative && !path.isAbsolute(relative) && !relative.split('/').includes('..'), 'Unsafe application values path');
    const resolved = fs.realpathSync(path.join(root,relative));
    check(resolved === path.join(root,relative), 'Application values path must not use symlinks');
    return resolved;
  };
  const source = filename('/work/preprod',config.sourceFile);
  const target = filename('/work/prod',config.targets.find(t=>t.name==='prod').file);
  const load = file => yaml.load(fs.readFileSync(file,'utf8'),{schema:yaml.JSON_SCHEMA,maxDepth:100});
  const before = {preprod:load(source),prod:load(target)};
  const result = prepare(before.preprod,before.prod,config,load('/config/application-defaults.yaml'));
  for(const [environment,file] of [['preprod',source],['prod',target]]) {
    if(JSON.stringify(before[environment])!==JSON.stringify(result[environment])) {
      fs.writeFileSync(file,yaml.dump(result[environment],{schema:yaml.JSON_SCHEMA,noRefs:true,lineWidth:-1}));
      console.log('Prepared '+environment+' applications in '+file);
    }
  }
}
