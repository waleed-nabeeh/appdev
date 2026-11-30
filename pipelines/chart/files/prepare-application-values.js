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
async function buildMissing(api, document, config, input, sleep, now, log = () => {}) {
  const names = require('./application-promotion.js').selectedServices(input.services, config.catalog);
  const applications = document?.['argocd-applications']?.applications || {};
  const missing = names.filter(name => applications[config.sourcePrefix + name]?.overrideValues?.image?.tag === 'initial');
  if (!missing.length) { log('No selected services need an initial preprod build'); return []; }
  check(/^[a-z0-9-]+$/.test(input.namespace) && /^[a-f0-9-]{36}$/.test(input.uid), 'Invalid preparation identity');
  const scope = input.scope;
  check(['backend','frontend'].includes(scope), 'Invalid build scope');
  const base = '/apis/tekton.dev/v1/namespaces/' + input.namespace + '/pipelineruns';
  const name = scope + '-onboard-' + input.uid;
  const run = {apiVersion:'tekton.dev/v1', kind:'PipelineRun', metadata:{name,namespace:input.namespace,
    labels:{'customer.mofa.gov.sa/preparation':input.uid}}, spec:{pipelineRef:{name:'application-'+scope+'-build'},
    taskRunTemplate:{serviceAccountName:input.serviceAccount},timeouts:{pipeline:'20m0s',tasks:'19m0s'},
    params:[{name:'services',value:missing.join(',')}]}};
  let launcher;
  try { launcher=await api('POST',base,run); }
  catch(error) { if(error.status!==409)throw error; launcher=await api('GET',base+'/'+name); }
  check(launcher.metadata?.labels?.['customer.mofa.gov.sa/preparation'] === input.uid &&
    launcher.spec?.pipelineRef?.name === run.spec.pipelineRef.name &&
    launcher.spec?.params?.find(p=>p.name==='services')?.value === missing.join(','), 'Existing onboarding run has different inputs');
  log('Initial preprod build launcher: '+name+'; services: '+missing.join(','));
  const deadline = now() + 45*60*1000;
  const wait = async name => {
    check(/^[a-z0-9-]+$/.test(name), 'Invalid build run result');
    while(now()<deadline) {
      const result=await api('GET',base+'/'+name);
      const condition=result.status?.conditions?.find(c=>c.type==='Succeeded');
      if(condition?.status==='False')throw Error('Initial preprod build failed: '+name+'; inspect its logs before retrying promotion');
      if(condition?.status==='True')return result;
      await sleep(5000);
    }
    throw Error('Initial preprod build is still running; inspect '+name+' and rerun promotion after it completes');
  };
  launcher=await wait(name);
  const results=launcher.status.results || launcher.status.pipelineResults || [];
  const child=results.find(r=>r.name==='build-pipeline-run')?.value;
  check(typeof child==='string' && child.startsWith(scope+'-build-fanout-'), 'Launcher did not report the expected build run');
  log('Waiting for initial preprod build: '+child);
  const built=await wait(child);
  check(built.spec?.pipelineRef?.name === 'application-'+scope+'-build-fanout' || built.spec?.pipelineSpec,
    'Initial build did not execute the expected fanout');
  log('Initial preprod build completed: '+child);
  return missing;
}
module.exports = {prepare, buildMissing};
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
  const loadSource = () => yaml.load(fs.readFileSync(source,'utf8'),{schema:yaml.JSON_SCHEMA,maxDepth:100});
  if (process.env.ACTION === 'build-missing') {
    const {kubeClient}=require('./backend-dispatch.js');
    buildMissing(kubeClient(fs,require('node:https')),loadSource(),config,{services:process.env.SERVICES,namespace:process.env.NAMESPACE,uid:process.env.TASK_UID,scope:process.env.SCOPE,serviceAccount:process.env.BUILD_SERVICE_ACCOUNT},ms=>new Promise(resolve=>setTimeout(resolve,ms)),Date.now,console.log).catch(error=>{console.error(error.message);process.exitCode=1;});
  } else {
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
}
