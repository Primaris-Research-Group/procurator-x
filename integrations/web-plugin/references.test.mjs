// X 0.3.11: reference files. The owner sends build material in the chat; a build or master run takes it along. The plan the
// owner approves names each file by name, size and sha256; the files wait in the build store; the relay hands them to the builder.
import {test} from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import crypto from 'node:crypto';
import {spawnSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
process.env.PROCURATOR_EDITION = 'x';
const {Builds, validatePlan, parsePacketMarkdown} = await import('./builds.mjs');
const {parseMasterMarkdown, validateMasterPlan} = await import('./master.mjs');
const {ReferenceStore, referenceIds, referenceLines, safeName, sizeText, NEEDS_CORE} = await import('./references.mjs');

const RELAY = path.join(path.dirname(fileURLToPath(import.meta.url)), '..', 'builder', 'build-relay.py');
const args = {repo: 'example-user/demo', title: 'Use the files', goal: 'Put the page from the reference files under site/.', acceptance: [], paths: ['site/'], request_id: 'req-refs-0001'};
const A = 'lib_0123456789ab', B = 'lib_ffffffffffff';
const sha = d => crypto.createHash('sha256').update(d).digest('hex');
const LIB = {[A]: {name: 'site.zip', data: Buffer.concat([Buffer.from('PK\x03\x04'), crypto.randomBytes(5000)])}, [B]: {name: 'notes/plan.md', data: Buffer.from('# Plan\nUse the hero image.\n')}};

function fixture({references = true, contract = 3} = {}) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'refs-')), inbox = path.join(dir, 'inbox'), store = path.join(dir, 'procurator-build');
  fs.mkdirSync(inbox); fs.mkdirSync(path.join(store, 'builders'), {recursive: true});
  fs.writeFileSync(path.join(store, 'builders', 'box.json'), JSON.stringify({name: 'box', label: 'Workbench', seen_at: Date.now(), repos: ['example-user/demo'], agents: {claude: true, codex: false}, branches: {}, contract, references}));
  const sent = [], asked = [];
  const gateway = async (method, params) => { if (method === 'send') sent.push(params); return method === 'sessions.describe' ? {session: {deliveryContext: {channel: 'telegram', to: '100000001', accountId: 'default'}}} : {}; };
  let now = Date.now();
  const builds = new Builds(store, gateway, () => now);
  builds.refs = new ReferenceStore(store, {inbox});
  const lib = {...LIB};
  builds.askReferences = async (items, exp) => {
    asked.push({items, exp});
    return {items: items.map(id => {
      if (!lib[id]) throw new Error('Unknown library item.');
      const file = crypto.randomBytes(16).toString('hex') + '.bin';
      fs.writeFileSync(path.join(inbox, file), lib[id].data);
      return {id, name: lib[id].name, bytes: lib[id].data.length, sha256: sha(lib[id].data), kind: 'document', file};
    })};
  };
  return {dir, store, inbox, sent, asked, builds, lib, tick: ms => { now += ms; }};
}

test('references: ids are checked where the plan is read, in the tool, a BUILD.md and a MASTER.md', () => {
  assert.deepEqual(referenceIds(undefined), []);
  assert.deepEqual(referenceIds([A, B]), [A, B]);
  assert.deepEqual(referenceIds(`[${A}, "${B}"]`), [A, B]);
  assert.throws(() => referenceIds([A, A]), /same file twice/);
  assert.throws(() => referenceIds(['site.zip']), /library item ids/);
  assert.throws(() => referenceIds(['../../etc/passwd']), /library item ids/);
  assert.throws(() => referenceIds(Array.from({length: 11}, (_, i) => 'lib_' + String(i).padStart(12, '0'))), /at most 10/);
  const b = [{name: 'box', label: 'Workbench', online: true, repos: ['example-user/demo'], agents: {claude: true}, branches: {}, contract: 3, references: true}];
  assert.deepEqual(validatePlan({...args, references: [A]}, b).references, [A]);
  assert.equal(validatePlan(args, b).plan.references, undefined, 'a build without files has the plan it always had');
  assert.deepEqual(parsePacketMarkdown(`---\nrepo: example-user/demo\nreferences: [${A}, ${B}]\n---\n# Use the files\n## Goal\nPut the page under site/.\n`).references, [A, B]);
  const md = `---\nrepo: example-user/demo\nreferences: ${A}\n---\n# Site\n## Goals\n- g1: the page is under site/\n`;
  assert.equal(parseMasterMarkdown(md).references, A);
  assert.deepEqual(validateMasterPlan({master_markdown: md, request_id: 'req-master-01'}, b).references, [A]);
  assert.deepEqual(validateMasterPlan({master_markdown: md, request_id: 'req-master-01', references: [B]}, b).references, [B], 'the tool\'s list wins over the front matter');
});

test('names are made plain and different; the review lists every file and what the approval covers', () => {
  assert.equal(safeName('notes/plan.md'), 'notes_plan.md');
  assert.equal(safeName('..\\..\\evil.sh'), '_.._evil.sh');
  assert.equal(safeName('\u0000\n'), 'file');
  assert.equal(safeName('a.zip', ['A.ZIP']), 'a-2.zip');
  assert.equal(safeName('Makefile', ['Makefile', 'Makefile-2']), 'Makefile-3');
  assert.deepEqual(referenceLines(undefined), []);
  const lines = referenceLines([{name: 'site.zip', bytes: 5004}, {name: 'plan.md', bytes: 27}]);
  assert.match(lines[0], /^Reference files \(2, 4\.9 KB in all\): copied to the builder .* This approval covers exactly these files\.$/);
  assert.deepEqual(lines.slice(1), ['• site.zip (4.9 KB)', '• plan.md (27 bytes)', '']);
  assert.equal(sizeText(3 * 1048576), '3.0 MB');
});

test('prepare: the files become part of the plan and wait in the build store; the review names them; the inbox is emptied', async () => {
  const {builds, sent, store, inbox, asked} = fixture();
  const out = await builds.prepare({...args, references: [A, B]});
  assert.equal(out.status, 'awaiting_approval');
  const r = builds.find(builds.read(), out.id);
  assert.deepEqual(r.plan.references, [{id: A, name: 'site.zip', bytes: LIB[A].data.length, sha256: sha(LIB[A].data)}, {id: B, name: 'notes_plan.md', bytes: LIB[B].data.length, sha256: sha(LIB[B].data)}]);
  assert.deepEqual(asked, [{items: [A, B], exp: true}]);
  assert.deepEqual(fs.readdirSync(inbox), [], 'nothing is left in the inbox');
  assert.deepEqual(fs.readFileSync(path.join(store, 'refs', out.id, '0')), LIB[A].data);
  assert.deepEqual(fs.readFileSync(path.join(store, 'refs', out.id, '1')), LIB[B].data);
  assert.equal(fs.statSync(path.join(store, 'refs', out.id, '0')).mode & 0o777, 0o600);
  const review = sent[0].message;
  assert.match(review, /Reference files \(2, 4\.9 KB in all\)/);
  assert.match(review, /• site\.zip \(4\.9 KB\)\n• notes_plan\.md \(27 bytes\)/);
  assert.deepEqual(builds.reviewData(r).references, [{name: 'site.zip', bytes: LIB[A].data.length}, {name: 'notes_plan.md', bytes: 27}]);
  assert.deepEqual(builds.view(r).reference_files, ['site.zip', 'notes_plan.md']);
  const again = await builds.prepare({...args, references: [A, B]});
  assert.equal(again.id, out.id, 'the same request and the same files are the same build');
  assert.deepEqual(fs.readdirSync(inbox), []);
});

test('the approval code covers the files: other bytes under the same request are a different build', async () => {
  const {builds, lib} = fixture();
  const out = await builds.prepare({...args, references: [B]});
  const r = builds.find(builds.read(), out.id);
  const plain = await builds.prepare({...args, request_id: 'req-refs-0002'});
  assert.notEqual(builds.find(builds.read(), plain.id).hash, r.hash, 'with and without files are different plans');
  lib[B] = {name: 'notes/plan.md', data: Buffer.from('# Plan\nUse the OTHER image.\n')};
  await assert.rejects(builds.prepare({...args, references: [B]}), /request_id was already used for a different build/);
});

test('approve: the files must still be there, byte for byte; then the relay serves them to the builder that claimed the build', async () => {
  const {builds, store} = fixture();
  const out = await builds.prepare({...args, references: [A, B]});
  const r = builds.find(builds.read(), out.id);
  const f1 = path.join(store, 'refs', out.id, '1'), good = fs.readFileSync(f1);
  fs.chmodSync(f1, 0o600); fs.writeFileSync(f1, 'tampered after the review\n');
  assert.throws(() => builds.approve(out.id, r.hash), /reference files of this build are no longer on the server as they were reviewed/);
  assert.equal(fs.existsSync(path.join(store, 'queue', out.id + '.json')), false, 'nothing was queued');
  fs.writeFileSync(f1, good);
  assert.equal(builds.approve(out.id, r.hash).status, 'queued');
  const q = JSON.parse(fs.readFileSync(path.join(store, 'queue', out.id + '.json'), 'utf8'));
  assert.equal(q.plan.references.length, 2);
  // Core's own relay (0.59.8) reads what this plugin wrote. On an older Core the relay has no "ref"; that case is the next test's.
  const relay = (cmd, data = {}) => { const p = spawnSync('python3', [RELAY, '--builder', 'box', ...cmd.split(' ')], {input: JSON.stringify(data), encoding: 'utf8', env: {...process.env, PROCURATOR_BUILD_DIR: store}}); return JSON.parse(p.stdout.trim().split('\n').pop()); };
  const hello = relay('hello', {repos: ['example-user/demo'], agents: {claude: true}, references: true, contract: 3});
  assert.equal(hello.ok, true);
  const has = relay('ref ' + out.id + ' 0').error !== 'unknown command';
  if (has) {
    assert.equal(relay('ref ' + out.id + ' 0').error, 'not your build', 'not before it is claimed');
    assert.equal(relay('pull').job.id, out.id);
    const got = relay('ref ' + out.id + ' 1');
    assert.equal(got.name, 'notes_plan.md');
    assert.deepEqual(Buffer.from(got.data, 'base64'), good);
  }
});

test('refused before anything is prepared: an old server, an old builder, a file the library does not give', async () => {
  const old = fixture();
  old.builds.askReferences = async () => { throw new Error('Unknown library action.'); };
  await assert.rejects(old.builds.prepare({...args, references: [A]}), e => e.message === NEEDS_CORE);
  assert.equal(old.builds.read().jobs.length, 0);
  const noBuilder = fixture({references: false});
  await assert.rejects(noBuilder.builds.prepare({...args, references: [A]}), /Reference files need builder 1\.8\.6 or later, and Workbench is older/);
  assert.deepEqual(noBuilder.asked, [], 'the library is not asked for files no builder can take');
  assert.equal((await noBuilder.builds.prepare(args)).status, 'awaiting_approval', 'a build without files still goes to an older builder');
  // A new builder on an old server: the old relay drops what the builder said, so the server is what to update.
  const oldServer = fixture({references: false});
  fs.writeFileSync(path.join(oldServer.store, 'builders', 'box.json'), JSON.stringify({name: 'box', label: 'Workbench', seen_at: Date.now(), repos: ['example-user/demo'], agents: {claude: true}, branches: {}, contract: 3, version: '1.8.6'}));
  await assert.rejects(oldServer.builds.prepare({...args, references: [A]}), e => e.message === NEEDS_CORE);
  const f = fixture();
  await assert.rejects(f.builds.prepare({...args, references: ['lib_000000000000']}), /Unknown library item/);
  f.builds.askReferences = async items => { throw new Error('"budget.xlsx" is not shared with conversations (the owner sets this in the Library tab), so it cannot go to a build.'); };
  await assert.rejects(f.builds.prepare({...args, references: [A]}), /not shared with conversations/);
  assert.equal(f.builds.read().jobs.length, 0);
  assert.equal(fs.existsSync(path.join(f.store, 'refs')) ? fs.readdirSync(path.join(f.store, 'refs')).length : 0, 0);
});

test('a file that does not arrive whole, or is too large, is refused and the inbox is still emptied', async () => {
  const f = fixture();
  const real = f.builds.askReferences;
  f.builds.askReferences = async (items, exp) => { const out = await real(items, exp); fs.appendFileSync(path.join(f.inbox, out.items[0].file), 'x'); return out; };
  await assert.rejects(f.builds.prepare({...args, references: [A]}), /did not arrive whole from the library/);
  assert.deepEqual(fs.readdirSync(f.inbox), []);
  f.builds.askReferences = async (items, exp) => { const out = await real(items, exp); out.items[0].bytes = 26 * 1024 * 1024; return out; };
  await assert.rejects(f.builds.prepare({...args, references: [A]}), /a reference file is at most 25 MB/);
  assert.deepEqual(fs.readdirSync(f.inbox), []);
  f.builds.askReferences = async (items, exp) => { const out = await real(items, exp); out.items[0].file = '../../etc/passwd'; return out; };
  await assert.rejects(f.builds.prepare({...args, references: [A]}), /was not understood/);
  assert.equal(fs.existsSync('/etc/passwd'), true, 'a file name that is not an inbox name is never opened or removed');
  f.builds.askReferences = async (items, exp) => { const out = await real(items, exp); out.items.pop(); return out; };
  await assert.rejects(f.builds.prepare({...args, references: [A, B]}), /did not answer for every reference file/);
  assert.equal(f.builds.read().jobs.length, 0);
});

test('files stay on the server only while their build is pending or running', async () => {
  const {builds, store, tick} = fixture();
  const a = await builds.prepare({...args, references: [A]});
  const b = await builds.prepare({...args, request_id: 'req-refs-0003', references: [B]});
  const refs = () => fs.readdirSync(path.join(store, 'refs')).sort();
  await builds.sweep();
  assert.deepEqual(refs(), [a.id, b.id].sort());
  builds.cancel(a.id);
  await builds.sweep();
  assert.deepEqual(refs(), [b.id], 'a discarded review takes its files with it');
  builds.approve(b.id, builds.find(builds.read(), b.id).hash);
  await builds.sweep();
  assert.deepEqual(refs(), [b.id], 'a queued build keeps them');
  tick(31 * 60000);
  const c = await builds.prepare({...args, request_id: 'req-refs-0004', references: [A]});
  tick(31 * 60000);
  await builds.sweep();
  assert.deepEqual(refs(), [b.id], 'a review nobody approved in time takes its files with it');
  assert.equal(builds.find(builds.read(), c.id).status, 'expired');
});

test('a master run takes reference files the same way, and its review lists them', async () => {
  const {builds, sent, store} = fixture();
  const md = `---\nrepo: example-user/demo\nreferences: [${A}]\n---\n# Site from the archive\n## Goals\n- g1: the page from the archive is under site/\n`;
  const out = await builds.prepare({master_markdown: md, request_id: 'req-master-02'});
  const r = builds.find(builds.read(), out.id);
  assert.equal(r.plan.kind, 'master');
  assert.equal(r.plan.references[0].name, 'site.zip');
  assert.match(sent[0].message, /^MASTER RUN REVIEW/);
  assert.match(sent[0].message, /Reference files \(1, 4\.9 KB in all\)[^\n]*\n• site\.zip \(4\.9 KB\)/);
  assert.ok(fs.existsSync(path.join(store, 'refs', out.id, '0')));
});
