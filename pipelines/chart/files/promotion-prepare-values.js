'use strict';
function check(ok, message) { if (!ok) throw Error(message); }
function mapEnvironment(app, mapping) {
  check(['prod', 'dr'].includes(mapping.environment), 'Invalid environment mapping');
  const environment = mapping.environment;
  check(['project','clusterName','routeDomain','sourceRouteDomain'].every(key => typeof mapping[key] === 'string' && mapping[key]), 'Incomplete assumed environment mapping');
  const runtime = mapping.runtimeEnvironment || 'Production';
  check(/^[A-Za-z0-9_-]+$/.test(runtime), 'Invalid runtime environment');
  const configurationName = value => typeof value === 'string' ? value.replace(/appsettings\.(pre|prod|dr)\.json/g, 'appsettings.' + runtime + '.json') : value;
  const token = value => typeof value === 'string' ? value.replace(/(^|[-_.])pre(?=$|[-_.])/g, '$1' + environment) : value;
  const secret = value => {
    const changed = token(value);
    return typeof changed === 'string' && changed.endsWith('-appsettings') && !/-(prod|dr)-appsettings$/.test(changed) ?
      changed.slice(0, -'-appsettings'.length) + '-' + environment + '-appsettings' : changed;
  };
  if (app.project === 'preproduction-core-apps') app.project = mapping.project;
  app.destination ||= {};
  if (mapping.namespaces?.[app.destination.namespace]) app.destination.namespace = mapping.namespaces[app.destination.namespace];
  if ((!app.destination.name && !app.destination.server) || app.destination.name === 'pre' || app.destination.server === 'https://kubernetes.default.svc') {
    delete app.destination.server;
    app.destination.name = mapping.clusterName;
  }
  const values = app.overrideValues || {};
  const host = values.route?.host;
  if (host && mapping.sourceRouteDomain && host.endsWith('.' + mapping.sourceRouteDomain)) {
    const prefix = host.slice(0, -('.' + mapping.sourceRouteDomain).length).replace(/-(dev|pre)$/, '-' + environment);
    values.route.host = prefix + '.' + mapping.routeDomain;
  }
  for (const ref of values.envFrom?.secrets || []) ref.name = secret(ref.name);
  for (const ref of values.envFrom?.configMaps || []) ref.name = token(ref.name);
  for (const ref of values.env?.fromSecretKey || []) ref.secretName = secret(ref.secretName);
  for (const ref of values.env?.fromConfigMapKey || []) ref.configMapName = token(ref.configMapName);
  for (const volume of values.extraVolumes || []) {
    volume.name = token(volume.name);
    if (volume.secret) {
      volume.secret.secretName = secret(volume.secret.secretName);
      for (const item of volume.secret.items || []) {item.key = configurationName(token(item.key)); item.path = configurationName(token(item.path));}
    }
    if (volume.configMap) volume.configMap.name = token(volume.configMap.name);
  }
  let configurationMount = false;
  for (const mount of values.extraVolumeMounts || []) {
    mount.name = token(mount.name);
    if (/\/appsettings\.(pre|prod|dr|Production)\.json$/.test(mount.mountPath || '')) configurationMount = true;
    mount.mountPath = configurationName(token(mount.mountPath));
    if (mount.subPath) mount.subPath = configurationName(token(mount.subPath));
  }
  if (configurationMount) {
    values.env ||= {}; values.env.plain ||= {};
    // PROD and DR run in Production mode, using their own namespace-scoped Secret data.
    values.env.plain.ASPNETCORE_ENVIRONMENT = runtime;
    values.env.plain.DOTNET_ENVIRONMENT = runtime;
  }
  return app;
}
function prepareValues(document, sourcePrefix, targetPrefix, mapping) {
  check(sourcePrefix !== targetPrefix, 'Preparation needs distinct source and target prefixes');
  const output = JSON.parse(JSON.stringify(document));
  const applications = output?.['argocd-applications']?.applications;
  check(applications && typeof applications === 'object' && !Array.isArray(applications), 'Expected argocd-applications.applications');
  for (const [key, app] of Object.entries(applications)) {
    if (!key.startsWith(sourcePrefix)) continue;
    const destination = targetPrefix + key.slice(sourcePrefix.length);
    check(!Object.hasOwn(applications, destination), 'Both old and new Application keys exist: ' + destination);
    check(!app.name || app.name === key, 'Custom Application name needs review: ' + key);
    app.name = destination;
    applications[destination] = app;
    delete applications[key];
  }
  // Preparation is Git-only. The cloned environment settings are not deployment-ready.
  for (const [key, app] of Object.entries(applications)) {
    app.autoSync = false;
    if (mapping && key.startsWith(targetPrefix)) mapEnvironment(app, mapping);
  }
  return output;
}
module.exports = {prepareValues, mapEnvironment};
if (require.main === module) {
  const fs = require('node:fs'), path = require('node:path'), yaml = require('/config/js-yaml.js');
  const config = JSON.parse(fs.readFileSync('/config/promotion.json', 'utf8'));
  const root = fs.realpathSync('/work/repo');
  const safePath = relative => {
    check(typeof relative === 'string' && /^[A-Za-z0-9_./-]+$/.test(relative) && !path.isAbsolute(relative) && !relative.split('/').includes('..'), 'Invalid values path');
    const filename = path.join(root, relative);
    // Existing app-chart directory is required; no writes through symlinks.
    check(fs.realpathSync(path.dirname(filename)) === path.dirname(filename), 'Values directory must exist without symlinks');
    if (fs.existsSync(filename)) check(fs.realpathSync(filename) === filename, 'Values file uses a symlink');
    return filename;
  };
  check(config.targets.length === 2 && new Set(config.targets.map(t => t.file)).size === 2 && config.targets.every(t => t.file !== config.sourceFile), 'Source/target paths must be distinct');
  const source = yaml.load(fs.readFileSync('/work/approved-source.yaml','utf8'), {schema:yaml.JSON_SCHEMA});
  for (const target of config.targets) {
    const filename = safePath(target.file);
    const exists = fs.existsSync(filename);
    const seed = config.initialValues?.[target.name];
    const current = exists ? yaml.load(fs.readFileSync(filename,'utf8'), {schema:yaml.JSON_SCHEMA}) :
      (seed ? yaml.load(seed, {schema:yaml.JSON_SCHEMA}) : source);
    const prepared = prepareValues(current, config.sourcePrefix, target.applicationPrefix, config.environmentMappings?.[target.name]);
    if (!exists || JSON.stringify(current) !== JSON.stringify(prepared)) {
      fs.writeFileSync(filename, '# TEMPORARY Git-only preparation: review destinations, routes and Secret references before deployment.\n' + yaml.dump(prepared,{schema:yaml.JSON_SCHEMA,noRefs:true,lineWidth:-1}), {mode:0o664});
      console.log((exists ? 'Updated environment values in ' : 'Created ') + target.file);
    } else console.log('Already prepared: ' + target.file);
  }
  fs.writeFileSync('/work/targets.txt',config.targets.map(t=>t.file).join('\n')+'\n');
  fs.writeFileSync('/work/watched.txt',[config.sourceFile,...config.targets.map(t=>t.file)].join('\n')+'\n');
}
