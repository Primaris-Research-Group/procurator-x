// v0.4.0 (MA-07): separate dialogue from changes. Pass criteria from the plan, on the real build store (builds.mjs) with a
// stand-in builder:
//   * "Would skipping signing help?" leaves the worker inbox empty (talking, and even proposing, writes nothing for the builder);
//   * an owner-confirmed change applies once; a second confirmation says it was already applied;
//   * a bare "yes", a wrong code, an expired or superseded proposal, a changed plan or a newer question authorizes nothing;
//   * a reserved control string typed as chat (into /x) has no effect;
//   * the existing explicit commands still work; answers stay off for a builder that cannot check the question.
// Synthetic records only.
import {test} from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
process.env.PROCURATOR_EDITION = 'x';
const {Builds, questionId} = await import('./builds.mjs');
const {Proposals, registerControls, ANSWER_CONTRACT} = await import('./controls.mjs');

const args = {repo: 'example-user/demo', title: 'Atlas installer', goal: 'Build the signed installer.', acceptance: ['installer builds'], paths: ['src/'], request_id: 'req-atlas-01'};
function fixture({contract = 2} = {}) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'controls-'));
  fs.mkdirSync(path.join(dir, 'builders'), {recursive: true});
  fs.writeFileSync(path.join(dir, 'builders', 'mac.json'), JSON.stringify({name: 'mac', label: 'Mac', seen_at: Date.now(), repos: ['example-user/demo'],
    agents: {claude: true, codex: false}, default_agent: 'claude', branches: {'example-user/demo': 'main'}, contract}));
  const sent = [];
  const gateway = async (method, params) => { if (method === 'send') sent.push(params); return {}; };
  let now = Date.now();
  const builds = new Builds(dir, gateway, () => now);
  return {dir, sent, builds, tick: ms => { now += ms; }, clock: () => now};
}
async function running(f, report = {status: 'running', builder: 'mac'}, rid = 'req-atlas-01') {
  const a = await f.builds.prepare({...args, request_id: rid});
  f.builds.approve(a.id, f.builds.find(f.builds.read(), a.id).hash);
  fs.writeFileSync(path.join(f.dir, 'claims', a.id + '.json'), '{}');
  fs.writeFileSync(path.join(f.dir, 'reports', a.id + '.json'), JSON.stringify(report));
  await f.builds.sweep();
  return a.id;
}
const inbox = (f, id) => { try { return fs.readdirSync(path.join(f.dir, 'notes', id)); } catch { return []; } };
function wired(f, {scope = null, on = true} = {}) {
  const tools = [], cmds = {};
  const P = new Proposals(f.builds, {now: f.clock});
  registerControls({registerTool: (t, o) => tools.push([t, o])}, P, {scopeOf: () => scope, switchOn: async () => on,
    notify: (t, k) => f.builds.notify(t, k), cmd: (name, _d, fn) => { cmds[name] = fn; }});
  const tool = ctx => tools.find(([, o]) => o.name === 'run_change_propose')[0](ctx);
  const propose = async (a, ctx = {agentId: 'main', sessionKey: 'agent:main:conv-0123456789abcdef'}) => JSON.parse((await tool(ctx).execute('t', a)).content[0].text);
  return {P, tool, propose, cmds};
}
const reviewLine = f => /\/xconfirm (C[0-9a-f]{11}) ([0-9a-f]{12})/.exec(f.sent.at(-1).message);

test('talking, and proposing, leave the worker inbox empty; only the owner\'s line applies it, once', async () => {
  const f = fixture(); const id = await running(f);
  const {propose, cmds} = wired(f, {scope: {role: 'run', job_key: id}});
  // "Would skipping signing help?" is answered in the conversation: no tool, nothing for the builder.
  assert.deepEqual(inbox(f, id), []);
  const out = await propose({kind: 'note', text: 'Skip Windows signing for now; sign in the next run.', job: 'ffffffffffffffff'});
  assert.equal(out.state, 'proposed');
  assert.equal(out.code, undefined, 'the model never sees the confirmation code');
  assert.deepEqual(inbox(f, id), [], 'a proposal writes nothing for the builder');
  const review = f.sent.at(-1).message;
  assert.match(review, /^CHANGE REVIEW — C[0-9a-f]{11}/);
  assert.match(review, new RegExp('Run: Atlas installer \\(' + id + '\\)'), "a run's conversation proposes for its own run, whatever it names");
  assert.match(review, /send the agent this note: "Skip Windows signing for now; sign in the next run\."/);
  const [, op, code] = reviewLine(f);
  assert.match(cmds.xconfirm('yes'), /Send the entire line/);
  assert.match(cmds.xconfirm(op), /Send the entire line/);
  assert.throws(() => cmds.xconfirm(op + ' ' + '0'.repeat(12)), /not the one for proposal/);
  assert.deepEqual(inbox(f, id), []);
  assert.match(cmds.xconfirm(op + ' ' + code), /queued for run/);
  assert.equal(inbox(f, id).length, 1);
  assert.match(cmds.xconfirm(op + ' ' + code), /already applied/);
  assert.equal(inbox(f, id).length, 1, 'applied once');
  fs.rmSync(path.join(f.dir, 'notes', id, inbox(f, id)[0]));        // the relay hands it over
  assert.equal(new Proposals(f.builds).list(id)[0].receipt.state, 'delivered');
});

test('expired, superseded, a changed plan and a stopped run authorize nothing', async () => {
  const f = fixture(); const id = await running(f);
  const {propose, cmds, P} = wired(f, {scope: {role: 'x'}});
  await propose({kind: 'note', text: 'First version.', job: id});
  const [, op1, code1] = reviewLine(f);
  await propose({kind: 'note', text: 'Second version.', job: id});
  assert.throws(() => cmds.xconfirm(op1 + ' ' + code1), /replaced by a newer one/);
  const [, op2, code2] = reviewLine(f);
  f.tick(31 * 60000);
  assert.throws(() => cmds.xconfirm(op2 + ' ' + code2), /expired/);
  await propose({kind: 'cancel', job: id});
  const [, op3, code3] = reviewLine(f);
  const j = f.builds.read(); f.builds.find(j, id).hash = 'changed-plan'; f.builds.save(j);
  assert.throws(() => cmds.xconfirm(op3 + ' ' + code3), /plan changed/);
  assert.deepEqual(inbox(f, id), []);
  assert.equal(f.builds.find(f.builds.read(), id).status, 'running');
  assert.deepEqual(P.list(id).map(p => p.state), ['refused', 'expired', 'superseded']);
});

test('the tool is the main agent\'s only', () => {
  const f = fixture();
  const {tool} = wired(f);
  assert.equal(tool({agentId: 'phone', sessionKey: 'agent:phone:x'}), undefined);
  assert.equal(tool({agentId: 'main', sessionKey: 'agent:main:main'}).name, 'run_change_propose');
});

test('a scope change is a new plan review, not a proposal; answers need a builder that checks the question', async () => {
  const f = fixture(); const id = await running(f, {status: 'waiting_owner', builder: 'mac', question: 'Sign the Windows build now?'});
  const {propose} = wired(f, {scope: {role: 'x'}});
  assert.match((await propose({kind: 'scope', text: 'Add SSO to this run.', job: id})).error, /new plan review/);
  assert.match((await propose({kind: 'answer', text: 'Yes, sign it.', job: id})).error, /cannot check which question/);
  assert.deepEqual(inbox(f, id), []);
  assert.equal(f.sent.filter(m => /CHANGE REVIEW/.test(m.message)).length, 0, 'no review was sent for either');
});

test('with a builder that checks the question, an answer applies once and a newer question refuses a stale one', async () => {
  const f = fixture({contract: ANSWER_CONTRACT}); const id = await running(f, {status: 'waiting_owner', builder: 'mac', question: 'Sign the Windows build now?'});
  const {propose, cmds} = wired(f, {scope: {role: 'run', job_key: id}});
  await propose({kind: 'answer', text: 'Yes, sign it.'});
  const [, op, code] = reviewLine(f);
  fs.writeFileSync(path.join(f.dir, 'reports', id + '.json'), JSON.stringify({status: 'waiting_owner', builder: 'mac', question: 'Which certificate?'}));
  await f.builds.sweep();
  assert.throws(() => cmds.xconfirm(op + ' ' + code), /newer question/);
  await propose({kind: 'answer', text: 'The company certificate.'});
  const [, op2, code2] = reviewLine(f);
  assert.match(cmds.xconfirm(op2 + ' ' + code2), /queued/);
  assert.equal(inbox(f, id).length, 1);
  assert.equal(questionId('Which certificate?'), new Proposals(f.builds).read().items.at(-1).question_id);
});

test('off: nothing is proposed; a reserved line typed as chat applies nothing; the explicit commands still work', async () => {
  const f = fixture(); const id = await running(f);
  const off = wired(f, {scope: {role: 'x'}, on: false});
  assert.match((await off.propose({kind: 'note', text: 'hi there', job: id})).error, /controls are off/);
  const on = wired(f, {scope: {role: 'x'}});
  await on.propose({kind: 'note', text: 'Use the new icon.', job: id});
  const [, op, code] = reviewLine(f);
  // The owner types the line into /x (a conversation message), not as a command: it is chat, and nothing applies it.
  assert.deepEqual(inbox(f, id), []);
  assert.equal(on.P.list(id)[0].state, 'proposed', `"/xconfirm ${op} ${code}" written as chat changed nothing`);
  // /buildnote (the explicit command's code path) still writes the owner's note directly.
  f.builds.note(id, 'An explicit owner note.');
  assert.equal(inbox(f, id).length, 1);
});

test('the dashboard confirms with the passkey session through the same writer, and only for its own run', async () => {
  const f = fixture(); const id = await running(f); const other = await running(f, undefined, 'req-atlas-02');
  const {propose} = wired(f, {scope: {role: 'x'}});
  await propose({kind: 'note', text: 'From the dashboard.', job: id});
  const [, op, code] = reviewLine(f);
  const owner = m => ({principal: 'owner', method: m});
  assert.match((await f.builds.ownerAction({request_id: 'conf-000001', kind: 'confirm', body: {id, op, code}, owner: owner('session')})).error, /passkey/);
  assert.match((await f.builds.ownerAction({request_id: 'conf-000002', kind: 'confirm', body: {id: other, op, code}, owner: owner('passkey')})).error, /not for this run/);
  const ok = await f.builds.ownerAction({request_id: 'conf-000003', kind: 'confirm', body: {id, op, code}, owner: owner('passkey')});
  assert.equal(ok.receipt.state, 'queued');
  assert.equal(ok.receipt.via, 'dashboard');
  assert.equal(inbox(f, id).length, 1);
  assert.deepEqual(inbox(f, other), []);
});
