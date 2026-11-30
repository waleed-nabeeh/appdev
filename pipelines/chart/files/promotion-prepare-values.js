'use strict';
function check(ok, message) { if (!ok) throw Error(message); }
function prepareValues(document, sourcePrefix, targetPrefix) {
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
  for (const app of Object.values(applications)) app.autoSync = false;
  return output;
}
module.exports = {prepareValues};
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
    const prepared = prepareValues(current, config.sourcePrefix, target.applicationPrefix);
    if (!exists || JSON.stringify(current) !== JSON.stringify(prepared)) {
      fs.writeFileSync(filename, '# TEMPORARY Git-only preparation: review destinations, routes and Secret references before deployment.\n' + yaml.dump(prepared,{schema:yaml.JSON_SCHEMA,noRefs:true,lineWidth:-1}), {mode:0o664});
      console.log((exists ? 'Updated Application names in ' : 'Created ') + target.file);
    } else console.log('Already prepared: ' + target.file);
  }
  fs.writeFileSync('/work/targets.txt',config.targets.map(t=>t.file).join('\n')+'\n');
  fs.writeFileSync('/work/watched.txt',[config.sourceFile,...config.targets.map(t=>t.file)].join('\n')+'\n');
}
