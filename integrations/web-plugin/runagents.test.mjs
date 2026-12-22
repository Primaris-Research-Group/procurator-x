// v0.4.0 plan, MA-02: one conversation per approved Master Run. Duplicate approval callbacks, an offline worker, a restarted
// gateway and a run approved while the gateway was down all end with one thread per run; a second run on the same repository
// gets its own; nothing here starts, approves or steers a build. Synthetic records.
import {test} from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {RunAgents, withRunAgents} from './runagents.mjs';

const RUN_A = 'a1b2c3d4e5f60718', RUN_B = '0f1e2d3c4b5a6978', LEGACY = '9a8b7c6d5e4f3021';
const job = (id, status = 'queued', kind = 'master', extra = {}) => ({id, status, approvedAt: status === 'pending' ? undefined : 1, plan: {kind, title: 'Atlas installer ' + id, repo: 'example-org/atlas-installer'}, ...extra});

// Core's store, as far as this module sees it: one thread per (role, job), whatever the number of calls.
function core({on = true, failFirst = 0} = {}) {
  const threads = new Map(), calls = [], saves = [];
  let fails = failFirst;
  const call = async (action, args, privileged) => {
    calls.push(action);
    if (action !== 'conv_shared_save') assert.equal(privileged, true);
    if (action === 'conv_status') { if (on === 'old') throw new Error('Unknown action conv_status'); return {on}; }
    if (action === 'conv_thread_ensure') {
      if (fails > 0) { fails--; throw new Error('broker busy'); }
      const k = args.role + ':' + (args.job || '');
      if (!threads.has(k)) threads.set(k, {id: (threads.size + 1).toString(16).padStart(16, '0'), role: args.role, job_key: args.job || ''});
      return threads.get(k);
    }
    if (action === 'conv_session_bind') return {session_key: 'agent:main:conv-' + args.thread, generation: 1};
    if (action === 'conv_shared_save') { saves.push({...args, privileged}); return {saved: true, id: 'F' + saves.length, kind: args.kind}; }
    throw new Error('not allowed here: ' + action);
  };
  return {call, threads, calls, saves};
}
const store = jobs => ({read: () => ({jobs}), approve: id => ({id, status: 'queued'})});
const tick = () => new Promise(r => setTimeout(r, 5));

test('duplicate approval callbacks and a restarted gateway end with one thread per run', async () => {
  const c = core(), jobs = [job(RUN_A)];
  const a = new RunAgents({builds: store(jobs), call: c.call, log: () => {}});
  await Promise.all([a.enrollId(RUN_A), a.enrollId(RUN_A), a.enrollId(RUN_A)]);
  const again = new RunAgents({builds: store(jobs), call: c.call, log: () => {}});   // the gateway restarted
  await again.reconcile();
  assert.deepEqual([...c.threads.keys()].sort(), ['run:' + RUN_A, 'x:']);
});

test('a second run on the same repository gets its own conversation; builds, unapproved and legacy runs get none', async () => {
  const c = core();
  const a = new RunAgents({builds: store([job(RUN_A), job(RUN_B, 'running'), job('c'.repeat(16), 'pending'), job(LEGACY, 'done', 'build'), job('d'.repeat(16), 'expired')]), call: c.call, log: () => {}});
  const r = await a.reconcile();
  assert.equal(r.enrolled, 2);
  assert.deepEqual([...c.threads.keys()].sort(), ['run:' + RUN_A, 'run:' + RUN_B, 'x:'].sort());
});

test('an offline worker changes nothing: the thread exists from approval, before any claim', async () => {
  const c = core(), jobs = [job(RUN_A, 'pending')];
  const b = store(jobs);
  b.approve = id => { jobs[0].status = 'queued'; jobs[0].approvedAt = 2; return {id, status: 'queued', online: []}; };
  const a = new RunAgents({builds: b, call: c.call, log: () => {}});
  withRunAgents(b, a);
  const out = b.approve(RUN_A, 'hash');
  assert.deepEqual(out, {id: RUN_A, status: 'queued', online: []}, 'the approval answer is unchanged');
  await tick(); await tick();
  assert.ok(c.threads.has('run:' + RUN_A));
});

test('the approval never waits for, or fails because of, the conversation', async () => {
  const c = core({failFirst: 1}), jobs = [job(RUN_A)];
  const b = store(jobs); let slow;
  const a = new RunAgents({builds: b, call: (...x) => new Promise(r => { slow = r; }).then(() => c.call(...x)), log: () => {}});
  withRunAgents(b, a);
  const t0 = Date.now(); assert.equal(b.approve(RUN_A).status, 'queued'); assert.ok(Date.now() - t0 < 50);
  slow?.();
  const retry = new RunAgents({builds: b, call: c.call, log: () => {}});
  await retry.reconcile().catch(() => {});        // the first ensure fails (busy): counted, not thrown
  await retry.reconcile();
  assert.ok(c.threads.has('run:' + RUN_A), 'the next reconcile enrolls it');
});

test('on a Core without conversations, or with them off, it does nothing', async () => {
  for (const on of [false, 'old']) {
    const c = core({on});
    const a = new RunAgents({builds: store([job(RUN_A)]), call: c.call, log: () => {}});
    assert.deepEqual(await a.reconcile(), {on: false, enrolled: 0});
    assert.deepEqual(c.calls, ['conv_status']);
  }
});

test('a run that ended tells the other conversations how, once, from its own conversation', async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'ra-'));
  const c = core(), jobs = [job(RUN_A, 'running')];
  const b = {...store(jobs), dir, report: id => ({pr_url: 'https://github.com/example-org/atlas-installer/pull/7'})};
  const a = new RunAgents({builds: b, call: c.call, log: () => {}});
  await a.reconcile();
  assert.equal(c.saves.length, 0, 'still running: nothing to tell');
  jobs[0].status = 'done';
  await a.reconcile(); await a.reconcile();
  assert.equal(c.saves.length, 1, 'once');
  assert.equal(c.saves[0].kind, 'outcome');
  assert.equal(c.saves[0].privileged, false, 'saved as the run conversation, through the same path as its tools');
  assert.match(c.saves[0].session, /^agent:main:conv-/);
  assert.match(c.saves[0].text, /ended: done\. Draft PR: https:\/\/github\.com\/example-org\/atlas-installer\/pull\/7/);
  const again = new RunAgents({builds: b, call: c.call, log: () => {}});   // a restarted gateway
  await again.reconcile();
  assert.equal(c.saves.length, 1, 'not again after a restart');
});

test('a new thread never starts, approves or steers a job', async () => {
  const c = core();
  const a = new RunAgents({builds: store([job(RUN_A), job(RUN_B)]), call: c.call, log: () => {}});
  await a.reconcile();
  const allowed = new Set(['conv_status', 'conv_thread_ensure', 'conv_session_bind', 'conv_shared_save']);
  assert.ok(c.calls.every(x => allowed.has(x)), c.calls.join(','));
  assert.ok(!c.calls.some(x => /build|master|approve|cancel/.test(x)));
});
