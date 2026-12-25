// X 0.3.8: the assistant reads a repository before it sends a build for it, and the review says what it read and what it advises.
import {test} from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
process.env.PROCURATOR_EDITION = 'x';
const {Builds, registerBuilds, addon} = await import('./builds.mjs');
const {adviceFor, adviceLines, registerRepos, GITHUB_READ} = await import('./repos.mjs');
const args = {repo: 'example-user/demo', title: 'Whole numbers', goal: 'Make div return whole numbers.', acceptance: ['div(7, 2) is 3'], request_id: 'req-advice-01'};
const ADVICE = 'tests/test_calc.py expects div(7, 2) == 3.5, so this breaks a test. Say whether that test should change.';

function fixture(looked) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'repos-')), sent = [], tools = {}, asked = [], bys = [], make = {};
  fs.mkdirSync(path.join(dir, 'builders'), {recursive: true});
  fs.writeFileSync(path.join(dir, 'builders', 'mac.json'), JSON.stringify({name: 'mac', label: 'Mac', seen_at: Date.now(), repos: ['example-user/demo'], agents: {claude: true}, branches: {}, contract: 3}));
  const builds = new Builds(dir, async (m, p) => { if (m === 'send') sent.push(p.message); return m === 'sessions.describe' ? {session: {deliveryContext: {channel: 'telegram', to: '100000001'}}} : {}; });
  builds.looked = async (repo, by) => { asked.push(repo); bys.push(by); if (looked instanceof Error) throw looked; return looked; };
  registerBuilds({registerTool: (f, o) => { tools[o.name] = f({agentId: 'main', sessionKey: 'agent:main:main', sessionId: 's1'}); make[o.name] = f; }, registerCommand: () => {}}, builds, () => {});
  clearInterval(globalThis[Symbol.for('procurator.builds.sweep')]);
  const run = async (name, a) => { const r = await tools[name].execute('x', a); return {...JSON.parse(r.content[0].text), failed: r.isError === true}; };
  return {builds, sent, run, asked, bys, make, set: v => { looked = v; }};
}
const READ = {connected: true, covered: true, looked: true, files: ['src/calc.py', 'tests/test_calc.py'], changes: [], ops: ['overview', 'read'], error: null};

test('no build before the repository was read, and none without advice; then the review carries both', async () => {
  const f = fixture({...READ, looked: false, files: []});
  let o = await f.run('build_prepare', {...args, advice: ADVICE});
  assert.ok(o.failed); assert.match(o.error, /^Read example-user\/demo first: github_read .*same request_id.*Nothing was prepared\.$/);
  f.set(READ);
  o = await f.run('build_prepare', args);
  assert.ok(o.failed); assert.match(o.error, /say in advice what you found/);
  assert.deepEqual([f.sent.length, f.builds.read().jobs.length], [0, 0]);
  o = await f.run('build_prepare', {...args, advice: ADVICE});
  assert.equal(o.status, 'awaiting_approval'); assert.match(o.reply, /Do not repeat them/);
  const lines = f.sent[0].split('\n'), at = lines.indexOf('My advice:');
  assert.equal(lines[at + 1], ADVICE); assert.equal(lines[at + 2], 'I read this repository first: src/calc.py, tests/test_calc.py'); assert.ok(at < lines.indexOf('Goal:'), 'above the goal');
  const r = f.builds.find(f.builds.read(), o.id);
  assert.equal(r.plan.advice, undefined, 'the approval covers what the builder does, not the advice');
  f.builds.approve(o.id, r.hash);
  assert.ok(!fs.readFileSync(path.join(f.builds.dir, 'queue', o.id + '.json'), 'utf8').includes('expects div'), 'and the builder gets the task alone');
});

test('the same packet again shows the newer advice; a master run follows the same rule', async () => {
  const f = fixture(READ);
  const a = await f.run('build_prepare', {...args, advice: ADVICE}), b = await f.run('build_prepare', {...args, advice: 'The owner decided: that test changes too. Fits the code as it is.'});
  assert.equal(a.id, b.id); assert.match(f.sent[1], /My advice:\nThe owner decided/);
  const md = '---\nrepo: example-user/demo\n---\n# Tidy the calculator\n\n## Goals\n- g1: Dividing by zero gives a clear error.\n';
  f.set({...READ, looked: false});
  const m = await f.run('master_prepare', {markdown: md, request_id: 'req-master-adv', advice: ADVICE});
  assert.match(m.error, /^Read example-user\/demo first/);
  f.set(READ);
  const ok = await f.run('master_prepare', {markdown: md, request_id: 'req-master-adv', advice: ADVICE});
  assert.equal(ok.status, 'awaiting_approval', ok.error); assert.match(f.sent.at(-1), /^MASTER RUN REVIEW[^]*My advice:\ntests\/test_calc\.py expects[^]*\nGoals:/);
});

test('not connected, or GitHub does not answer: the build goes on and the review says that nobody read it', async () => {
  for (const [looked, why] of [[{connected: false, covered: false, looked: false}, /not read this repository: GitHub access is not connected for example-user \(dashboard: Builds, GitHub access\)/],
    [{...READ, looked: false, error: 'GitHub did not answer. Try again in a minute.'}, /not read this repository: GitHub did not answer/], [new Error('down'), /not read this repository: the reading service did not answer/]]) {
    const f = fixture(looked), o = await f.run('build_prepare', args);
    assert.equal(o.status, 'awaiting_approval'); assert.match(f.sent[0], why); assert.ok(!f.sent[0].includes('My advice:'));
  }
});

test('the owner\'s own packet (/buildfrom, the dashboard) needs no advice', async () => {
  const f = fixture({...READ, looked: false});
  const o = await f.builds.prepare(args);
  assert.equal(o.status, 'awaiting_approval'); assert.deepEqual(f.asked, []); assert.ok(!/advice|read this repository/.test(f.sent[0]));
  assert.deepEqual(adviceLines(null), []);
});

test('Dec 24: a new conversation has to read again; what it opened last comes first, a pull request is named as one', async () => {
  const f = fixture({...READ, files: ['app/calc.py', 'tests/test_calc.py', 'README.md'], changes: ['pull request 5']});
  await f.run('build_prepare', {...args, advice: ADVICE});
  assert.match(f.sent[0], /\nI read this repository first: app\/calc\.py, tests\/test_calc\.py, README\.md, pull request 5\n/);
  await f.make.build_prepare({agentId: 'main', sessionKey: 'agent:main:main', sessionId: 's2'}).execute('x', {...args, advice: ADVICE});
  assert.equal(f.bys.length, 2); assert.notEqual(f.bys[0], f.bys[1], '/new is another conversation');
});

test('advice is plain text of a bounded length', () => {
  const a = adviceFor('a/b', 'x\u0000\u200b' + 'y'.repeat(5000), READ);
  assert.equal(a.text.length, 1500); assert.ok(a.text.startsWith('xy'));
  assert.match(adviceLines({...a, files: Array.from({length: 9}, (_, i) => 'f' + i)}).at(-1), /f0, f1, f2, f3, f4, f5 and 3 more$/);
});

test('github_read goes to the broker\'s model socket, for the main agent only', async () => {
  const calls = [], reg = [];
  registerRepos({registerTool: (f, o) => reg.push([f, o])}, async (...a) => { calls.push(a); if (a[1].op === 'read') throw new Error('No such file'); return {op: 'repos', count: 2}; });
  assert.equal(reg[0][1].name, 'github_read'); assert.equal(reg[0][0]({agentId: 'phone'}), undefined);
  const t = reg[0][0]({agentId: 'main'});
  assert.equal(JSON.parse((await t.execute('x', {op: 'repos'})).content[0].text).count, 2);
  assert.equal(calls[0].length, 2, 'not the owner socket'); assert.equal(calls[0][0], 'github_read'); assert.equal(calls[0][1].op, 'repos'); assert.match(calls[0][1].by, /^[0-9a-f]{16}$/);
  await t.execute('x', {op: 'repos', by: 'mine'}); assert.equal(calls[1][1].by, calls[0][1].by, 'the model cannot name another conversation');
  const bad = await t.execute('x', {op: 'read'});
  assert.ok(bad.isError); assert.match(bad.content[0].text, /No such file/);
  assert.match(GITHUB_READ.description, /cannot change, merge or comment/);
  // Dec 25 2026: asked to "connect GitHub", the assistant offered a vault sign-in to github.com. The tool says where the connection is.
  assert.match(GITHUB_READ.description, /dashboard \(Builds, GitHub access\)/);
  assert.match(GITHUB_READ.description, /never by a browser or vault sign-in to github\.com and never with a token in chat/);
  assert.match(GITHUB_READ.description, /procurator_manual section=xsetup/);
});

test('the add-on brings the tool and asks the broker over the owner socket what was read', async () => {
  const calls = [], names = [], mk = fs.mkdirSync;
  fs.mkdirSync = () => {};                       // the store's folder exists only in the gateway
  globalThis[Symbol.for('procurator.builds.actions')] = true;   // no dashboard action loop in this test
  let store;
  try { store = addon.register({registerTool: (f, o) => names.push(o.name), registerCommand: () => {}}, {broker: async (...a) => { calls.push(a); return READ; }, gateway: async () => ({}), ownerContext: () => {}, meter: {}}); }
  finally { fs.mkdirSync = mk; clearInterval(globalThis[Symbol.for('procurator.builds.sweep')]); }
  assert.ok(names.includes('github_read'));
  calls.length = 0;
  assert.deepEqual(await store.looked('a/b', 'c1'), READ); assert.deepEqual(calls[0], ['github_read', {op: 'looked', repo: 'a/b', by: 'c1'}, true]);
  assert.match(addon.capabilityLines()[0], /github_read reads every GitHub repository/);
});

test('the manual section the add-on brings says how to set up, connect GitHub and update, for the assistant to guide', () => {
  const sections = addon.manualSections();
  assert.deepEqual(Object.keys(sections), ['builds', 'xsetup']);
  const [title, text] = sections.xsetup;
  assert.match(title, /set up, connect GitHub, update/);
  assert.match(text, /^For the assistant: .*You cannot do any of it and must not say you did/);
  assert.match(text, /Never ask for a token, key or password in chat or in a photo/);
  // GitHub: the dashboard, with a token; not the browser.
  assert.match(text, /opens Builds, then GitHub access/);
  assert.match(text, /never by signing in to github\.com in a browser: no vault login, no \/homesignin and no password/);
  // The update: the server first, the add-on, one restart, then the box; nothing is registered again.
  const order = ['/manual updating', 'sudo bash install-x.sh', 'docker restart -t 60 procurator-openclaw-gateway-1', 'install-procurator-builder-server.sh and SHA256SUMS.txt', 'READY'];
  const at = order.map(w => text.indexOf(w, text.indexOf('UPDATE,')));
  assert.ok(at.every(i => i > 0) && at.every((i, n) => n === 0 || i > at[n - 1]), at.join(' '));
  assert.match(text, /nothing is registered again/);
  // No owner literals: no address, no account name.
  assert.doesNotMatch(text, /\b\d{1,3}(\.\d{1,3}){3}\b/);
  // Each paragraph is one line, so a search answers with the paragraph that has the words.
  assert.equal(text.split('\n').length, 5);
});
