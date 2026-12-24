// X 0.3.2: what PROCURATOR-X writes to its owner, in Spanish (i18n/es.x.json, read by PROCURATOR 0.58.8's i18n.mjs beside its own).
// The catalogue is checked everywhere; the messages themselves are built by builds.mjs and translated where Core has the reader.
import {test} from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
process.env.PROCURATOR_EDITION = 'x';
const here = new URL('.', import.meta.url), read = p => fs.readFileSync(new URL(p, here), 'utf8');
const CAT = JSON.parse(read('./i18n/es.x.json'));
const {Builds} = await import('./builds.mjs');
const i18n = await import('./i18n.mjs').catch(() => null);
const reads = i18n && i18n.tr('BUILD REVIEW — a', 'es') !== 'BUILD REVIEW — a';

test('the catalogue: every sentence has its Spanish, with the same data and the same commands', () => {
  const names = s => [...new Set([...s.matchAll(/\{(\w+)/g)].map(m => m[1]))].sort();
  for (const [en, es] of CAT.patterns) assert.deepEqual(names(en), names(es), en);
  for (const [en, es] of [...CAT.patterns, ...Object.entries(CAT.lines)]) {
    assert.ok(es.trim() && es !== en, en);
    for (const c of en.match(/(?<![\w<])\/(build|master)[a-z]+/g) || []) assert.ok(es.includes(c), `${c} in: ${en}`);
  }
  const web = new URL('../web/i18n/es.x.json', here);
  if (fs.existsSync(web)) assert.equal(fs.readFileSync(web, 'utf8'), read('./i18n/es.x.json'), 'the web broker and the plugin read the same words');
});

test('the review, the start and the end of a build, in Spanish: our words change, the approval line and the owner\'s words do not', {skip: !reads && 'this PROCURATOR does not read an add-on\'s words (0.58.8 does)'}, async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'builds-es-')), sent = [];
  fs.mkdirSync(path.join(dir, 'builders'), {recursive: true});
  fs.writeFileSync(path.join(dir, 'builders', 'mac.json'), JSON.stringify({name: 'mac', label: 'Mac', seen_at: Date.now(), repos: ['example-user/demo'], agents: {claude: true, codex: false}, branches: {}}));
  const gateway = async (method, params) => { if (method === 'send') sent.push(params); return method === 'sessions.describe' ? {session: {deliveryContext: {channel: 'telegram', to: '100000001', accountId: 'default'}}} : {}; };
  const builds = new Builds(dir, gateway, () => Date.now());
  const out = await builds.prepare({repo: 'example-user/demo', title: 'Add hello file', goal: 'Add src/hello.txt that says hello.', acceptance: ['src/hello.txt exists'], paths: ['src/'], request_id: 'req-hello-01'});
  const review = sent[0].message, es = i18n.tr(review, 'es'), a = review.split('\n'), b = es.split('\n');
  assert.equal(b.length, a.length);
  const same = a.filter((x, i) => x && x === b[i]);
  const line = `/buildapprove ${out.id} ${builds.find(builds.read(), out.id).hash}`;
  assert.deepEqual(same, ['Add src/hello.txt that says hello.', '• src/hello.txt exists', line], 'only the owner\'s words and the approval line are as they were');
  assert.match(b[0], new RegExp('^REVISIÓN DE BUILD — ' + out.id + '$'));
  const rep = {pr_url: 'https://github.com/example-user/demo/pull/7', pr_head: null, builder: 'mac', files: ['a'], file_count: 1, insertions: 1, deletions: 0, duration_s: 240, cost_usd: 0.42, tests: null, verification: null, summary: 'Added src/hello.txt.'};
  const done = i18n.tr(builds.doneText(builds.find(builds.read(), out.id), rep), 'es');
  for (const want of ['BUILD LISTO — ' + out.id, 'Pull request en borrador: https://github.com/example-user/demo/pull/7', 'Added src/hello.txt.', 'nada se fusiona ni se despliega']) assert.ok(done.includes(want), want);
  const bad = i18n.tr(builds.doneText(builds.find(builds.read(), out.id), {...rep, verification: {checks: [], review: null, rounds: 0, unresolved: null, screenshots: 0, screenshot_note: '', passed: false, gaps: ['Tests FAILED.']}}), 'es');
  assert.equal(bad.split('\n')[0], 'BUILD SIN VERIFICAR — ' + out.id, '0.3.6');
  assert.equal(i18n.tr('BUILD STILL WAITING — ' + out.id + ' (Add hello file)\nThe agent asked: Which one?\nYou decided: The first: always\nYou wrote: go on\nNot answered in time: Rename it?', 'es'),
    'EL BUILD SIGUE ESPERANDO — ' + out.id + ' (Add hello file)\nEl agente preguntó: Which one?\nUsted decidió: The first: always\nUsted escribió: go on\nSin respuesta a tiempo: Rename it?', '0.3.7: the words of the owner and the agent stay as they are');
  assert.equal(i18n.tr(review, 'en'), review, 'in English nothing is touched');
});
