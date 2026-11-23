'use strict';

// Verify live Azure state, not the potentially stale webhook mergeStatus.
async function verifyPullRequest(read, expected, sleep) {
  for (let attempt = 0; attempt < 7; attempt++) {
    const pr = await read();
    if (String(pr.pullRequestId) !== expected.id || pr.repository?.remoteUrl !== expected.repository ||
        pr.sourceRefName !== expected.source || pr.targetRefName !== expected.target || pr.forkSource) {
      throw new Error('PR identity or branches differ from the configured webhook');
    }
    if (pr.status !== 'active') throw new Error('PR is not active; no build launched');
    const pending = !pr.mergeStatus || ['notSet', 'queued'].includes(pr.mergeStatus);
    const same = pr.lastMergeSourceCommit?.commitId === expected.commit &&
      pr.lastMergeTargetCommit?.commitId === expected.targetCommit;
    if (!pending && !same) throw new Error('PR revision changed; use the latest PR update event');
    if (!pending && pr.mergeStatus === 'succeeded') return;
    if (!pending) throw new Error('PR merge status is ' + pr.mergeStatus + '; no build launched');
    if (attempt < 6) await sleep(10000);
  }
  throw new Error('PR merge evaluation is still pending; retry the launcher after Azure finishes');
}

function azureReader(repository, id, contents, https) {
  const target = new URL(repository);
  const match = /^(.*)\/_git\/([^/]+)$/.exec(target.pathname);
  if (target.protocol !== 'https:' || target.username || target.password || target.search || target.hash || !match || !/^\d{1,10}$/.test(id)) {
    throw new Error('Invalid Azure PR repository or ID');
  }
  let credential;
  // Match the longest credential path, respecting URL path boundaries.
  const entries = contents.split(/\r?\n/).flatMap(line => {
    try { return [new URL(line)]; } catch (_) { return []; }
  }).sort((a, b) => b.pathname.length - a.pathname.length);
  for (const entry of entries) {
    const path = entry.pathname.replace(/\/$/, '');
    if (entry.origin === target.origin && (target.pathname === path || target.pathname.startsWith(path + '/')) && entry.password) {
      credential = Buffer.from(decodeURIComponent(entry.username) + ':' + decodeURIComponent(entry.password)).toString('base64');
      break;
    }
  }
  if (!credential) throw new Error('No matching Azure credential in the existing Git Secret');
  const url = new URL(target.origin + match[1] + '/_apis/git/repositories/' + match[2] + '/pullrequests/' + id + '?api-version=6.0');
  return () => new Promise((resolve, reject) => {
    const request = https.get(url, {headers: {Authorization: 'Basic ' + credential, Accept: 'application/json'}}, response => {
      let body = '';
      response.on('data', chunk => {
        body += chunk;
        if (body.length > 2 * 1024 * 1024) request.destroy(new Error('Azure PR response too large'));
      });
      response.on('end', () => {
        if (response.statusCode !== 200) return reject(new Error('Azure PR check HTTP ' + response.statusCode));
        try { resolve(JSON.parse(body)); } catch (_) { reject(new Error('Invalid Azure PR response')); }
      });
      response.on('error', () => reject(new Error('Azure PR response failed')));
    });
    request.setTimeout(15000, () => request.destroy(new Error('Azure PR check timed out')));
    request.on('error', () => reject(new Error('Azure PR request failed; check connectivity and CA trust')));
  });
}

async function verifyFromEnv(config, fs, commit) {
  if (process.env.MODE === 'manual') return;
  const id = process.env.PR_ID || '';
  if (!/^\d{1,10}$/.test(id)) throw new Error('Diff builds require a valid pr-id');
  const expected = {id, repository: config.sourceUrl, commit,
    source: 'refs/heads/' + (process.env.PR_REVISION || '').replace(/^refs\/heads\//, ''),
    target: 'refs/heads/' + config.targetBranch.replace(/^refs\/heads\//, ''),
    targetCommit: process.env.PR_TARGET_COMMIT};
  // Read the mounted Secret directly: the Git step private HOME can have a different UID.
  const credentialsPath = process.env.PR_CREDENTIALS_PATH || '/credentials/git';
  const credentials = fs.readFileSync(credentialsPath + '/.git-credentials', 'utf8');
  await verifyPullRequest(azureReader(config.sourceUrl, id, credentials, require('node:https')), expected,
    ms => new Promise(resolve => setTimeout(resolve, ms)));
  console.log('PR ' + id + ' is active and conflict-free at the requested source and target revisions.');
}
module.exports = {verifyPullRequest, azureReader, verifyFromEnv};
