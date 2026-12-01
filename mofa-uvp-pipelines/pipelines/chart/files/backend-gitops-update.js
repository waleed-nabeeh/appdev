'use strict';

function check(ok, message) { if (!ok) throw new Error(message); }
function updateCore(document, record, config, expectedCommit, imageTag = '', versionTags = {}) {
  check(record.schemaVersion === 1 && record.succeeded === true, 'Only a successful batch can update GitOps');
  check(typeof expectedCommit === 'string' && expectedCommit.length === 40 && /^[a-f0-9]+$/.test(expectedCommit) && record.sourceCommit === expectedCommit, 'Batch source SHA mismatch');
  const expectedTag = imageTag === '' ? expectedCommit.slice(0, 8) : imageTag;
  check(typeof expectedTag === 'string' && expectedTag.length <= 128 && /^[A-Za-z0-9_]/.test(expectedTag) && !/[^A-Za-z0-9_.-]/.test(expectedTag), 'Invalid image-tag');
  check(Array.isArray(record.selected) && new Set(record.selected).size === record.selected.length, 'Invalid selected services');
  check(Array.isArray(record.failed) && record.failed.length === 0 && Array.isArray(record.notStarted) && record.notStarted.length === 0, 'Incomplete batch');
  const images = record.images;
  check(images && Object.keys(images).length === record.selected.length, 'Batch images do not match selection');
  const output = JSON.parse(JSON.stringify(document));
  const apps = output['argocd-applications']?.applications;
  check(apps && typeof apps === 'object' && !Array.isArray(apps), 'Expected argocd-applications.applications in GitOps values');
  const prefix = config.applicationNamePrefix ?? '';
  const suffix = config.applicationNameSuffix ?? '-dev';
  check(typeof prefix === 'string' && typeof suffix === 'string', 'Invalid GitOps application naming');
  for (const name of record.selected) {
    check(config.catalog.some(s => s.name === name), 'Unknown or disabled service: ' + name);
    const image = images[name];
    const repository = config.imageRepository + '/' + name;
    const tag = config.versioning?.enabled ? versionTags[name] : expectedTag;
    check(typeof tag === 'string' && tag.length <= 128 && /^[A-Za-z0-9_][A-Za-z0-9_.-]*$/.test(tag), 'Missing or invalid reserved version: ' + name);
    check(image && image.repository === repository && image.tag === tag, 'Unexpected image identity: ' + name);
    check(typeof image.digest === 'string' && image.digest.length === 71 && /^sha256:[a-f0-9]{64}$/.test(image.digest) && image.image === repository + '@' + image.digest, 'Invalid image digest: ' + name);
    const key = prefix + name + suffix;
    if (!Object.hasOwn(apps, key) && config.initializeApplications && config.applicationDefaults?.[key]) {
      apps[key] = JSON.parse(JSON.stringify(config.applicationDefaults[key]));
    }
    check(Object.hasOwn(apps, key), 'Missing GitOps application: ' + key);
    let target = apps[key].overrideValues?.image;
    if (config.initializeApplications) {
      check(!apps[key].name || apps[key].name === key, 'Application identity mismatch: ' + key);
      apps[key].overrideValues ||= {};
      target = apps[key].overrideValues.image ||= {};
      target.repository = repository;
      target.tag = typeof target.tag === 'string' ? target.tag : tag;
      delete target.digest;
    }
    check(target && target.repository === repository && typeof target.tag === 'string', 'GitOps repository mismatch: ' + key);
    check(!target.digest, 'Existing digest override requires promotion-aware handling: ' + key);
    if (config.versioning?.enabled) {
      const pattern = /^(\d+)\.(\d+)\.(\d+)-(alpha|beta|rc)\.(\d+)$/;
      const old = pattern.exec(target.tag), next = pattern.exec(tag);
      check(next, 'Expected a reserved semantic image version');
      if (old) {
        check(old[4] === next[4], 'Existing GitOps tag belongs to another lifecycle');
        const before = [old[1], old[2], old[3], old[5]].map(Number);
        const after = [next[1], next[2], next[3], next[5]].map(Number);
        const index = before.findIndex((n, i) => n !== after[i]);
        check(index < 0 || after[index] > before[index], 'Refusing stale GitOps version: ' + name);
      }
    }
    target.tag = image.tag;
  }
  return output;
}
module.exports = {updateCore};

if (require.main === module) {
  (async () => {
    const fs = require('node:fs');
    const path = require('node:path');
    const yaml = require('/config/js-yaml.js');
    const config = JSON.parse(fs.readFileSync('/config/config.json', 'utf8'));
    if (config.initializeApplications) {
      config.applicationDefaults = yaml.load(fs.readFileSync('/config/application-defaults.yaml', 'utf8'), {schema: yaml.JSON_SCHEMA});
    }
    let record;
    if (process.env.RELEASE_JSON) {
      check(!process.env.RELEASE_RECORD, 'Provide only one release input');
      // Fixed fanout passes its build Task results directly, without API access.
      record = JSON.parse(process.env.RELEASE_JSON);
    } else {
      const recordName = process.env.RELEASE_RECORD;
      const prefix = (config.scope || 'backend') + '-result-';
      check(typeof recordName === 'string' && recordName.startsWith(prefix) && /^[a-f0-9]{16}$/.test(recordName.slice(prefix.length)), 'Invalid batch record name');
      const {kubeClient} = require('/config/backend-dispatch.js');
      const api = kubeClient(fs, require('node:https'));
      const cm = await api('GET', '/api/v1/namespaces/' + process.env.NAMESPACE + '/configmaps/' + recordName);
      check(cm.immutable === true, 'Batch record must be immutable');
      record = JSON.parse(cm.data['release.json']);
    }
    const repo = fs.realpathSync('/work/repo');
    const relative = process.env.VALUES_FILE;
    check(relative && !path.isAbsolute(relative) && !relative.split('/').includes('..'), 'Invalid GitOps path');
    const filename = fs.realpathSync(path.join(repo, relative));
    check(filename.startsWith(repo + path.sep), 'GitOps path escapes repository');
    check(filename === path.resolve(repo, relative), 'GitOps values path must not contain symlinks');
    const original = fs.readFileSync(filename, 'utf8');
    const document = yaml.load(original, {schema: yaml.JSON_SCHEMA, maxDepth: 100});
    const updated = updateCore(document, record, config, process.env.SOURCE_COMMIT, process.env.IMAGE_TAG,
      JSON.parse(process.env.VERSION_TAGS_JSON || '{}'));
    if (JSON.stringify(updated) !== JSON.stringify(document)) {
      fs.writeFileSync(filename, yaml.dump(updated, {schema: yaml.JSON_SCHEMA, noRefs: true, lineWidth: -1, quotingType: '"'}));
    }
    console.log('GitOps services: ' + (record.selected.join(',') || '(none; no changes)'));
  })().catch(error => { console.error(error.message); process.exitCode = 1; });
}
