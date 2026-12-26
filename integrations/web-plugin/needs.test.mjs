// X 0.3.12: a plan says what it needs from the machine, and a master run can ask to change files outside its plan. Dec 26: a run found
// out five hours after its approval that a frozen check needed a browser the box did not have, and could not touch two lists in bin/.
import {test} from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {spawnSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
process.env.PROCURATOR_EDITION = 'x';
const {Builds, validatePlan, parsePacketMarkdown, registerBuilds} = await import('./builds.mjs');
const M = await import('./master.mjs');
const N = await import('./needs.mjs');
const BUILDER = path.join(path.dirname(fileURLToPath(import.meta.url)), '..', 'builder');
const HAS = {references: '', browser: 'Chrome 151.0.7922.34 · Playwright 1.64.1'};
const box = o => ({name: 'workbench', label: 'Workbench', seen_at: Date.now(), repos: ['example-user/demo'], agents: {claude: true, codex: false}, branches: {}, contract: 3, version: '1.8.7', ...o});
const md = (front = '', check = 'node tests/page.test.cjs') => `---\nrepo: example-user/demo\n${front}---\n# The page\n## Goals\n- g1: the page shows the greeting\n## Checks\n### g1 01-page\n\`\`\`sh\n${check}\n\`\`\`\n## Scope\n- may change: src/, tests/\n- never change: LICENSE\n`;
const PW = 'node -e "require(process.env.PROCURATOR_PLAYWRIGHT_PATH)"';

function fixture(...boxes) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'needs-')), sent = [];
  fs.mkdirSync(path.join(dir, 'builders'), {recursive: true});
  const put = b => fs.writeFileSync(path.join(dir, 'builders', b.name + '.json'), JSON.stringify(b));
  boxes.forEach(put);
  let now = Date.now(), n = 0;
  const gateway = async (method, params) => { if (method === 'send') sent.push(params.message); return method === 'sessions.describe' ? {session: {deliveryContext: {channel: 'telegram', to: '100000001', accountId: 'default'}}} : {}; };
  const builds = new Builds(dir, gateway, () => now);
  return {dir, sent, builds, put, tick: ms => { now += ms; }, master: text => builds.prepare({master_markdown: text, request_id: 'req-needs-' + String(++n).padStart(4, '0')})};
}

test('the plan\'s own words: a list, front matter, none; anything else is refused', () => {
  for (const v of [undefined, null, '']) assert.equal(N.needsSaid(v), null);
  for (const v of ['none', 'None', [], ['none'], '[]']) assert.deepEqual(N.needsSaid(v), []);
  for (const v of ['browser', '[browser]', '["Browser"]', ['browser', 'browser']]) assert.deepEqual(N.needsSaid(v), ['browser']);
  assert.throws(() => N.needsSaid('docker'), /needs: "docker" is not something a builder can be asked for\. Use: browser, or none\./);
  assert.equal(parsePacketMarkdown('---\nrepo: a/b\nneeds: browser\n---\n# T\n## Goal\nx\n').needs, 'browser');
  assert.equal(M.parseMasterMarkdown(md('needs: [browser]\n')).needs, '[browser]');
});

test('a check that names a browser counts; the builder reads the same words', () => {
  const yes = [PW, 'npx playwright test', '"$PROCURATOR_TEST_CHROME" --version', 'CHROME_BIN=x karma', 'python3 -c "from selenium import webdriver"', 'google-chrome --headless'];
  const no = ['npm test', 'grep -q hola src/hello.txt', 'echo chromatic', 'the browserslist file'];
  for (const t of yes) assert.deepEqual(N.needsFound([t]), ['browser'], t);
  for (const t of no) assert.deepEqual(N.needsFound([t]), [], t);
  const out = spawnSync('python3', ['-c', 'import sys,json\nsys.path.insert(0,sys.argv[1])\nimport worker as W\nprint(json.dumps([bool(W.NEEDS_BROWSER.search(t)) for t in json.loads(sys.argv[2])]))', BUILDER, JSON.stringify([...yes, ...no])], {encoding: 'utf8', env: {...process.env, PYTHONDONTWRITEBYTECODE: '1'}});
  assert.deepEqual(JSON.parse(out.stdout), [...yes.map(() => true), ...no.map(() => false)], out.stderr);
});

test('a workbench that has one: the plan carries the need, the review names it, and the approval covers it', async () => {
  const {builds, sent, master} = fixture(box({features: HAS}));
  for (const text of [md('needs: browser\n'), md('', PW)]) {
    const out = await master(text), r = builds.find(builds.read(), out.id);
    assert.deepEqual(r.plan.needs, ['browser']);
    assert.ok(sent.at(-1).includes('\nNeeds: a browser. Workbench has Chrome 151.0.7922.34 · Playwright 1.64.1.\n'), sent.at(-1));
    assert.deepEqual(builds.reviewData(r).needs, ['Needs: a browser. Workbench has Chrome 151.0.7922.34 · Playwright 1.64.1.']);
    builds.cancel(out.id);
  }
  const plain = await master(md());
  assert.equal('needs' in builds.find(builds.read(), plain.id).plan, false, 'a plan that needs nothing is the plan it always was');
  assert.ok(!/Needs:|browser/.test(sent.at(-1)));
  assert.equal(builds.status().builders[0].browser, HAS.browser);
});

test('a workbench that has none: nothing is prepared, and the owner reads the one command; needs: none is the way out for a mere mention', async () => {
  const {builds, sent, master} = fixture(box({features: {references: ''}}));
  await assert.rejects(master(md('', PW)), e => {
    assert.match(e.message, /^This plan needs a browser, and Workbench has none\. Nothing was prepared\. On the workbench, once: sudo bash install-procurator-builder-server\.sh --browser on/);
    assert.match(e.message, /if no check opens a page in it, say needs: none\.$/); return true;
  });
  await assert.rejects(master(md('needs: browser\n')), e => /has none/.test(e.message) && !/needs: none/.test(e.message));
  assert.equal(builds.read().jobs.length, 0); assert.equal(sent.length, 0);
  const out = await master(md('needs: none\n', 'grep -q playwright package.json'));
  assert.deepEqual(builds.find(builds.read(), out.id).plan.needs, [], 'the box is told too, so it does not ask about the word');
  assert.ok(!/Needs:|Note:/.test(sent.at(-1)));
  assert.equal(builds.status().builders[0].browser, 'none');
});

test('too old to say: what to update, or a note when the plan only names one', async () => {
  const old = fixture(box({version: '1.8.6'}));
  await assert.rejects(old.master(md('needs: browser\n')), /which a builder can have from 1\.8\.7; Workbench is older\. The owner updates the builder first/);
  const out = await old.master(md('', PW));
  assert.equal('needs' in old.builds.find(old.builds.read(), out.id).plan, false);
  assert.ok(old.sent.at(-1).includes('Note: the plan names a browser, and Workbench has not said whether it has one.'));
  const server = fixture(box({features: undefined}));                     // a 1.8.7 builder on a server that does not keep what it says
  await assert.rejects(server.master(md('needs: browser\n')), /this server is too old to know: that takes PROCURATOR 0\.59\.8 or later/);
  for (const bad of [[], 'browser', 7, {browser: 1}, {'Browser!': 'x'}]) assert.equal(Object.keys(N.featuresOf(bad) ?? {}).length, 0);
});

test('of two workbenches the one that has it; a build on a PC or a Mac goes on as before', async () => {
  const two = fixture(box({name: 'abox', label: 'A', features: {}}), box({name: 'bbox', label: 'B', features: HAS}));
  const out = await two.master(md('', PW));
  assert.equal(two.builds.find(two.builds.read(), out.id).plan.builder, 'bbox');
  const mac = [{...box({name: 'mac', label: 'Mac', contract: 2, version: '1.7.1'}), online: true, features: null}];
  const a = {repo: 'example-user/demo', title: 'Page test', goal: 'Test the page in a browser.', acceptance: ['npx playwright test passes'], request_id: 'req-mac-0001'};
  const v = validatePlan(a, mac);
  assert.equal(v.needs, null); assert.equal(N.settleNeeds(v.needs, N.needsFound(v.texts), mac), undefined);
  assert.throws(() => validatePlan({...a, needs: ['docker']}, mac), /not something a builder can be asked for/);
});

// ---------------------------------------------------------------------------------------------------- scope changes
async function running(o = {}) {
  const f = fixture(box({features: HAS}));
  const out = await f.master(md()), r = f.builds.find(f.builds.read(), out.id);
  f.builds.approve(out.id, r.hash);
  fs.mkdirSync(path.join(f.dir, 'progress'), {recursive: true});
  fs.writeFileSync(path.join(f.dir, 'claims', out.id + '.json'), '{}');
  const report = extra => fs.writeFileSync(path.join(f.dir, 'reports', out.id + '.json'), JSON.stringify({status: 'running', builder: 'workbench', summary: 'MASTER-STATE {}', progress_count: 1, updated_at: Date.now(), ...extra}));
  const progress = list => fs.writeFileSync(path.join(f.dir, 'progress', out.id + '.jsonl'), list.map(e => JSON.stringify({at: f.builds.now(), ...e})).join('\n') + '\n');
  report();
  const cmds = {};
  const KEY = Symbol.for('procurator.builds.sweep');
  registerBuilds({registerCommand: c => { cmds[c.name] = c; }}, f.builds, () => {});
  clearInterval(globalThis[KEY]);
  return {...f, id: out.id, report, progress, run: async (name, a) => (await cmds[name].handler({args: a})).text,
    notes: () => { try { return fs.readdirSync(path.join(f.dir, 'notes', out.id)).sort().map(n => JSON.parse(fs.readFileSync(path.join(f.dir, 'notes', out.id, n))).text); } catch { return []; } }};
}
const PATHS = ['bin/build_guides.py', 'docs/*.md'];
const ask = (id, paths = PATHS, digest = M.scopeDigest(id, PATHS), n = PATHS.length) => [...paths.map(p => ({t: 'info', name: 'master:scope-path', text: `${digest} ${p}`})),
  {t: 'question', name: 'master:scope', text: `o9 ${digest} ${n} the manual page must be listed there`}];

test('the box and the server compute the same code over the same paths', () => {
  const run = 'd'.repeat(16), out = spawnSync('python3', ['-c', 'import sys\nsys.path.insert(0,sys.argv[1])\nimport master as M\nprint(M.digest_scope(sys.argv[2], sys.argv[3:]))', BUILDER, run, ...[...PATHS].reverse()], {encoding: 'utf8', env: {...process.env, PYTHONDONTWRITEBYTECODE: '1'}});
  assert.equal(out.stdout.trim(), M.scopeDigest(run, PATHS), out.stderr);
});

test('SCOPE CHANGE: the owner sees every path and the reason, once; the approval line is bound to exactly these', async () => {
  const f = await running(), code = M.scopeDigest(f.id, PATHS);
  f.progress(ask(f.id));
  await f.builds.sweep(); await f.builds.sweep();
  const cards = f.sent.filter(m => m.startsWith('SCOPE CHANGE'));
  assert.equal(cards.length, 1);
  for (const want of [`SCOPE CHANGE — ${f.id} (The page)`, 'Objective o9 asks to change files your plan does not allow:', '\n• bin/build_guides.py\n• docs/*.md (every file that matches)\n', "Why, in the agent's words: the manual page must be listed there",
    'Still never changed: LICENSE', `\n/masterapprove ${f.id} ${code}\n`, `/masteranswer ${f.id} o9 <your answer>`]) assert.ok(cards[0].includes(want), want);
  assert.deepEqual(f.notes(), [], 'asking changes nothing');
  assert.equal(await f.run('masterapprove', `${f.id} ${code}`), `Scope change approved for master run ${f.id}: it may now change bin/build_guides.py, docs/*.md too.`);
  assert.deepEqual(f.notes(), ['CONTROL: approve-checks ' + code], 'the one approval path there was');
  assert.match(await f.run('masterapprove', `${f.id} ${'0'.repeat(16)}`), /^Goal checks 0{16} approved/, 'another code is about goal checks, and the box compares it');
  const log = f.builds.progress(f.id, 50).map(e => f.builds.progressLine(e)).join('\n');
  assert.ok(log.includes('o9 asks to change files outside the plan: the manual page must be listed there')); assert.ok(!log.includes(code));
});

test('a list that did not arrive whole, or whose code is over other paths, cannot be approved', async () => {
  const code = id => M.scopeDigest(id, PATHS);
  for (const list of [id => ask(id, ['bin/build_guides.py']), id => ask(id, [...PATHS, 'deploy/']), id => ask(id, ['bin/build_guides.py', '../x']), id => ask(id, ['bin/a.py', 'docs/*.md'])]) {
    const f = await running();
    f.progress(list(f.id));
    await f.builds.sweep();
    assert.equal(f.sent.filter(m => /SCOPE CHANGE —|outside your plan/.test(m)).length, 0, 'the rest may still be on its way');
    f.tick(3 * 60000); f.report({updated_at: f.builds.now()});
    fs.writeFileSync(path.join(f.dir, 'builders', 'workbench.json'), JSON.stringify(box({features: HAS, seen_at: f.builds.now()})));
    await f.builds.sweep();
    const m = f.sent.find(x => x.includes('did not arrive whole'));
    assert.ok(m && !m.includes('/masterapprove'), String(m));
    assert.match(await f.run('masterapprove', `${f.id} ${code(f.id)}`), /did not arrive whole, so it cannot be approved/);
    assert.deepEqual(f.notes(), []);
  }
});

test('a goal check that cannot run on the box is told at once, also when no objective waits on it alone', async () => {
  const f = await running();
  f.progress([{t: 'question', name: 'master:needs', text: 'Goal check g1-01-page.sh cannot run on this workbench: it needs a browser, and there is none here.'}]);
  await f.builds.sweep(); await f.builds.sweep();
  assert.equal(f.sent.filter(m => m.startsWith('MASTER RUN QUESTION — ' + f.id) && m.includes('cannot run on this workbench')).length, 1);
});

test('a whole folder is called one, and the card is in the owner\'s language where PROCURATOR can', async () => {
  const f = await running(), paths = ['bin/'];
  f.progress(ask(f.id, paths, M.scopeDigest(f.id, paths), 1));
  await f.builds.sweep();
  const card = f.sent.find(m => m.startsWith('SCOPE CHANGE'));
  assert.ok(card.includes('\n• bin/ (the whole folder)\n'));
  const i18n = await import('./i18n.mjs').catch(() => null);
  if (!i18n || i18n.tr('SCOPE CHANGE — a', 'es') === 'SCOPE CHANGE — a') return;                      // PROCURATOR 0.58.8 or later reads the add-on's words
  const es = i18n.tr(card, 'es');
  for (const want of ['CAMBIO DE ALCANCE — ' + f.id, 'El objetivo o9 pide cambiar archivos que su plan no permite:', '• bin/ (toda la carpeta)', 'Motivo, en palabras del agente: the manual page must be listed there',
    'Sigue sin poder cambiarse: LICENSE', '/masterapprove ' + f.id, 'O diga qué hacer en su lugar: /masteranswer ' + f.id + ' o9 <su respuesta>']) assert.ok(es.includes(want), want + '\n' + es);
  assert.ok(!/It leaves|Allow exactly/.test(es), es);
});

test('the review of a plan with limits on what it may change says that it can ask', async () => {
  const f = fixture(box({features: HAS}));
  await f.master(md());
  assert.ok(f.sent.at(-1).includes('If other files must change too, it asks you with the exact paths (SCOPE CHANGE) and leaves them alone until you approve.'));
});
