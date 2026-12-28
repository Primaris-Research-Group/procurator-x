import {test} from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {spawnSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
process.env.PROCURATOR_EDITION='x';   // 0.30.0: builds exist on PROCURATOR-X; the last test covers the standard edition
const {Builds, registerBuilds, validatePlan, parsePacketMarkdown}=await import('./builds.mjs');

const RELAY = path.join(path.dirname(fileURLToPath(import.meta.url)), '..', 'builder', 'build-relay.py');
const args = {repo: 'example-user/demo', title: 'Add hello file', goal: 'Add src/hello.txt that says hello.', acceptance: ['src/hello.txt exists'], paths: ['src/'], request_id: 'req-hello-01'};
const machine = (name, label) => (dir, extra = {}) => { fs.mkdirSync(path.join(dir, 'builders'), {recursive: true}); fs.writeFileSync(path.join(dir, 'builders', name + '.json'), JSON.stringify({name, label, seen_at: Date.now(), repos: ['example-user/demo'], agents: {claude: true, codex: false}, default_agent: 'claude', branches: {'example-user/demo': 'main'}, ...extra})); };
const mac = machine('mac', 'Mac'), windows = machine('windows', 'Windows PC');
function fixture() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'builds-'));
  const sent = [];
  const gateway = async (method, params) => { if (method === 'send') sent.push(params); return method === 'sessions.describe' ? {session: {deliveryContext: {channel: 'telegram', to: '100000001', accountId: 'default'}}} : {}; };
  let now = Date.now();
  const builds = new Builds(dir, gateway, () => now);
  return {dir, sent, builds, tick: ms => { now += ms; }};
}

test('packets are validated against the builders\' allowed repos and agents', () => {
  assert.throws(() => validatePlan(args, []), /No builder has checked in/);
  const b = [{name: 'mac', label: 'Mac', online: true, repos: ['example-user/demo'], agents: {claude: true, codex: false}, branches: {}}];
  assert.equal(validatePlan(args, b).plan.base, 'main');
  assert.equal(validatePlan(args, b).plan.agent, 'claude');
  assert.equal(validatePlan(args, b).plan.builder, 'any');
  assert.throws(() => validatePlan({...args, repo: 'someone/else'}, b), /not on the allowed list of any builder.*add-repo someone\/else/);
  assert.throws(() => validatePlan({...args, agent: 'codex'}, b), /Codex is not installed on Mac/);
  assert.throws(() => validatePlan({...args, builder: 'windows'}, b), /No builder named windows/);
  assert.throws(() => validatePlan({...args, base: '../main'}, b), /base must be a branch/);
  assert.throws(() => validatePlan({...args, paths: ['/etc']}, b), /paths must be/);
  assert.throws(() => validatePlan({...args, paths: ['../x']}, b), /paths must be/);
  assert.throws(() => validatePlan({...args, max_minutes: 90}, b), /5-60/);
  assert.throws(() => validatePlan({...args, shell: 'rm -rf /'}, b), /Unknown field/);
  assert.throws(() => validatePlan({...args, request_id: 'x'}, b), /request_id/);
  const two = [...b, {name: 'windows', label: 'Windows PC', online: true, repos: ['example-user/demo', 'example-user/site'], agents: {claude: true, codex: true}, branches: {'example-user/site': 'develop'}}];
  assert.equal(validatePlan({...args, agent: 'codex'}, two).plan.agent, 'codex', 'Codex is on the Windows PC');
  assert.equal(validatePlan({...args, repo: 'example-user/site'}, two).plan.base, 'develop');
  assert.throws(() => validatePlan({...args, repo: 'example-user/site', builder: 'mac'}, two), /not on the allowed list of Mac/);
  assert.equal(validatePlan({...args, builder: 'Windows'}, two).plan.builder, 'windows');
});

test('prepare sends the exact review; /buildapprove queues it once; wrong code queues nothing', async () => {
  const {dir, sent, builds} = fixture(); mac(dir);
  const out = await builds.prepare(args);
  assert.equal(out.status, 'awaiting_approval'); assert.equal(out.runs_on, 'Mac (online)');
  const review = sent[0].message;
  assert.equal(sent[0].to, '100000001'); assert.equal(sent[0].accountId, 'default');
  for (const want of ['BUILD REVIEW — ' + out.id, 'example-user/demo (from main, newest commit when it starts) · Claude Code', 'Runs on: Mac (online)', 'Done when:', '• src/hello.txt exists', 'Files it may change: src/', 'DRAFT pull request', `/buildapprove ${out.id} `]) assert.ok(review.includes(want), want);
  assert.ok(!/`/.test(review), 'no backticks in Telegram commands');
  const again = await builds.prepare(args);
  assert.equal(again.id, out.id, 'same request_id + same packet = same build');
  await assert.rejects(builds.prepare({...args, goal: 'Something else entirely, please.'}), /already used for a different build/);
  assert.throws(() => builds.approve(out.id, '0'.repeat(16)), /does not match/);
  assert.equal(fs.existsSync(path.join(dir, 'queue', out.id + '.json')), false);
  const r = builds.find(builds.read(), out.id);
  assert.equal(builds.approve(out.id, r.hash).status, 'queued');
  const q = JSON.parse(fs.readFileSync(path.join(dir, 'queue', out.id + '.json'), 'utf8'));
  assert.deepEqual(q.plan, r.plan); assert.equal(q.hash, r.hash);
  assert.throws(() => builds.approve(out.id, r.hash), /queued; nothing to approve/);
});

test('approval expires after 30 minutes', async () => {
  const {dir, builds, tick} = fixture(); mac(dir);
  const out = await builds.prepare(args); const r = builds.find(builds.read(), out.id);
  tick(31 * 60000);
  assert.throws(() => builds.approve(out.id, r.hash), /expired/);
});

test('the queue file is exactly what the droplet relay hands the Mac', {skip: spawnSync('python3', ['--version']).status !== 0}, async () => {
  const {dir, builds} = fixture(); mac(dir);
  const out = await builds.prepare(args); const r = builds.find(builds.read(), out.id); builds.approve(out.id, r.hash);
  const run = (cmd, input = '{}') => JSON.parse(spawnSync('python3', [RELAY, '--builder', 'mac', ...cmd.split(' ')], {input, env: {...process.env, PROCURATOR_BUILD_DIR: dir}, encoding: 'utf8'}).stdout.trim().split('\n').pop());
  run('hello', JSON.stringify({repos: ['example-user/demo'], label: 'Mac', agents: {claude: true}}));
  const pulled = run('pull').job;
  assert.equal(pulled.id, out.id); assert.deepEqual(pulled.plan, r.plan);
  assert.equal(run('pull').job, null);
  assert.equal(run('report ' + out.id, JSON.stringify({status: 'running', branch: 'procurator/' + out.id})).ok, true);
  assert.equal(builds.report(out.id).status, 'running'); assert.equal(builds.report(out.id).builder, 'mac');
  assert.equal(builds.builders()[0].label, 'Mac');
});

test('sweep tells the owner when the Mac starts, finishes, fails, and when it is offline', async () => {
  const {dir, sent, builds, tick} = fixture(); mac(dir);
  const a = await builds.prepare(args); builds.approve(a.id, builds.find(builds.read(), a.id).hash);
  const write = (id, rep) => fs.writeFileSync(path.join(dir, 'reports', id + '.json'), JSON.stringify({id, updated_at: Date.now(), ...rep}));
  sent.length = 0;
  write(a.id, {status: 'running', builder: 'mac'}); await builds.sweep(); await builds.sweep();
  assert.equal(sent.length, 1); assert.match(sent[0].message, /started on your Mac: Claude Code is working on example-user\/demo/); assert.match(sent[0].message, new RegExp('/buildcancel ' + a.id));
  write(a.id, {status: 'done', builder: 'mac', pr_url: 'https://github.com/example-user/demo/pull/7', tests: {status: 'passed', command: 'npm test'}, files: ['src/hello.txt'], file_count: 1, insertions: 1, deletions: 0, duration_s: 240, cost_usd: 0.42, summary: 'Added src/hello.txt.'});
  await builds.sweep(); await builds.sweep();
  assert.equal(sent.length, 2);
  for (const want of ['BUILD READY — ' + a.id, 'built on your Mac', 'Draft pull request: https://github.com/example-user/demo/pull/7', 'Tests: passed (npm test)', '1 file(s), +1/-0 lines, 4 min, ~$0.42', 'Added src/hello.txt.', 'nothing is merged or deployed']) assert.ok(sent[1].message.includes(want), want);
  assert.equal(builds.status(a.id).build.pr_url, 'https://github.com/example-user/demo/pull/7');
  // a forged PR link from the report file is not shown
  const b = await builds.prepare({...args, request_id: 'req-hello-02', title: 'Second build'}); builds.approve(b.id, builds.find(builds.read(), b.id).hash);
  write(b.id, {status: 'failed', message: 'Change blocked before pushing: blocked file: .env', pr_url: 'https://evil.example/pull/1'});
  await builds.sweep();
  const failed = sent.at(-1).message;
  assert.match(failed, /BUILD FAILED/); assert.match(failed, /blocked file: \.env/); assert.match(failed, /Nothing was pushed to GitHub/); assert.ok(!failed.includes('evil'));
  // offline Mac: one alert after 10 minutes
  const c = await builds.prepare({...args, request_id: 'req-hello-03', title: 'Third build'});
  mac(dir, {seen_at: Date.now() - 3600000}); builds.approve(c.id, builds.find(builds.read(), c.id).hash);
  const before = sent.length; tick(11 * 60000); await builds.sweep(); await builds.sweep();
  assert.equal(sent.length, before + 1); assert.match(sent.at(-1).message, /no builder that allows example-user\/demo is online \(Mac: last seen 1 h ago\)/);
  tick(24 * 3600000); await builds.sweep();
  assert.equal(builds.find(builds.read(), c.id).status, 'expired'); assert.match(sent.at(-1).message, /expired: no builder picked it up/);
  assert.ok(fs.existsSync(path.join(dir, 'cancel', c.id)), 'the relay will never hand it out');
});

test('cancel: pending is dropped, claimed asks the Mac to stop', async () => {
  const {dir, builds} = fixture(); mac(dir);
  const a = await builds.prepare(args);
  assert.equal(builds.cancel(a.id).status, 'cancelled');
  const b = await builds.prepare({...args, request_id: 'req-hello-02'}); builds.approve(b.id, builds.find(builds.read(), b.id).hash);
  assert.equal(builds.cancel(b.id).status, 'cancelled', 'not yet claimed: cancelled outright');
  assert.ok(fs.existsSync(path.join(dir, 'cancel', b.id)));
  const c = await builds.prepare({...args, request_id: 'req-hello-03'}); builds.approve(c.id, builds.find(builds.read(), c.id).hash);
  fs.writeFileSync(path.join(dir, 'claims', c.id + '.json'), '{}');
  assert.equal(builds.cancel(c.id).status, 'cancel_requested');
});

test('tools are main-agent only; commands are owner-only and plain text', async () => {
  const {dir, builds} = fixture(); mac(dir);
  const tools = [], commands = [];
  registerBuilds({registerTool: (f, o) => tools.push([f, o]), registerCommand: c => commands.push(c)}, builds, ctx => { if (!ctx.owner) throw new Error('Only the owner.'); });
  clearInterval(globalThis[Symbol.for('procurator.builds.sweep')]);
  assert.deepEqual(tools.map(([, o]) => o.name), ['build_prepare', 'build_status', 'build_cancel', 'master_prepare']);
  assert.equal(tools[0][0]({agentId: 'phone'}), undefined);
  const prep = tools[0][0]({agentId: 'main'});
  const out = JSON.parse((await prep.execute('x', args)).content[0].text);
  assert.equal(out.status, 'awaiting_approval');
  const status = JSON.parse((await tools[1][0]({agentId: 'main'}).execute('x', {})).content[0].text);
  assert.deepEqual(status.builders[0].repos, ['example-user/demo']); assert.equal(status.builds[0].id, out.id);
  const approve = commands.find(c => c.name === 'buildapprove');
  assert.match((await approve.handler({owner: false, args: 'x'})).text, /Only the owner/);
  assert.match((await approve.handler({owner: true, args: 'nonsense'})).text, /entire line/);
  const hash = builds.find(builds.read(), out.id).hash;
  assert.match((await approve.handler({owner: true, args: `${out.id} ${hash}`})).text, /approved and queued\. Mac picks it up/);
  const st = (await commands.find(c => c.name === 'buildstatus').handler({owner: true, args: ''})).text;
  assert.match(st, /Mac \(mac\): online/); assert.match(st, new RegExp(out.id + ' · queued · example-user/demo'));
  assert.ok(!/`/.test(st));
  assert.deepEqual(commands.map(c => c.name), ['buildapprove', 'buildcancel', 'buildstatus', 'buildreview', 'buildfrom', 'buildnote', 'buildlog',
    'masterstatus', 'masterpause', 'masterresume', 'mastercontinue', 'masterextend', 'masteranswer', 'masterapprove', 'masterredraft']);
});

test('two builders: the review names who can run it; a named builder is respected', async () => {
  const {dir, sent, builds} = fixture(); mac(dir, {seen_at: Date.now() - 7200000}); windows(dir, {agents: {claude: true, codex: true}});
  const a = await builds.prepare(args);
  assert.equal(a.runs_on, 'Windows PC (online)');
  assert.match(sent.at(-1).message, /Runs on: the first free of: Mac \(offline, last seen 2 h ago\), Windows PC \(online\)/);
  const b = await builds.prepare({...args, request_id: 'req-mac-only-1', builder: 'mac'});
  assert.match(sent.at(-1).message, /Runs on: Mac \(offline, last seen 2 h ago\)/);
  assert.equal(builds.find(builds.read(), b.id).plan.builder, 'mac');
  const st = builds.status();
  assert.deepEqual(st.builders.map(x => [x.name, x.online]), [['mac', false], ['windows', true]]);
});

test('a build can belong to a packet step; finishing it reports once to onFinish (Nov 6)', async () => {
  const f = fixture(); mac(f.dir);
  assert.throws(() => validatePlan({...args, mission: 'BG!'}, [{name: 'mac', label: 'Mac', online: true, repos: ['example-user/demo'], agents: {claude: true}, branches: {}}]), /mission must be/);
  assert.throws(() => validatePlan({...args, mission: 'bg', step: 'nope'}, [{name: 'mac', label: 'Mac', online: true, repos: ['example-user/demo'], agents: {claude: true}, branches: {}}]), /step must look like/);
  const r = await f.builds.prepare({...args, mission: 'bg', step: 'MAIN/s1'});
  const job = f.builds.read().jobs[0];
  assert.equal(job.mission, 'bg'); assert.equal(job.step, 'MAIN/s1');
  assert.equal(f.builds.status(r.id).build.mission, 'bg');
  f.builds.approve(r.id, job.hash);
  fs.writeFileSync(path.join(f.dir, 'reports', r.id + '.json'), JSON.stringify({status: 'done', builder: 'mac', pr_url: 'https://github.com/example-user/demo/pull/7', cost_usd: 0.3, tests: {status: 'passed'}, files: []}));
  const finished = [];
  f.builds.onFinish = async (job, rep) => finished.push([job.id, job.mission, job.step, rep.pr_url, rep.cost_usd]);
  await f.builds.sweep(); await f.builds.sweep();
  assert.deepEqual(finished, [[r.id, 'bg', 'MAIN/s1', 'https://github.com/example-user/demo/pull/7', 0.3]]);
  assert.ok(f.builds.read().jobs[0].recorded);
});

test('standard edition: build commands answer with the edition note and touch nothing',async()=>{
 process.env.PROCURATOR_EDITION='standard';
 try{
  const cmds={};const api={registerTool(){},registerCommand(c){cmds[c.name]=c;}};
  const dir=fs.mkdtempSync(path.join(os.tmpdir(),'builds-std-'));
  registerBuilds(api,new Builds(dir,{}),()=>{});
  const r=await cmds.buildapprove.handler({args:'0123456789abcdef 0123456789abcdef',channel:'telegram'});
  assert.match(r.text,/PROCURATOR-X/);
  assert.ok(!fs.existsSync(path.join(dir,'jobs.json')));
 }finally{process.env.PROCURATOR_EDITION='x';}
});

const BUILD_MD = `---
repo: example-user/demo
agent: claude
model: opus
paths: [src/, tests/]
max_minutes: 45
---
# Add a greeting file

## Goal
Add src/hello.txt with a friendly greeting.
Keep it to one line.

## Acceptance
- [ ] src/hello.txt exists
- [ ] tests pass

## Notes
The owner prefers Spanish.
`;

test('0.31.0: a BUILD.md packet is parsed into a plan; the model rides along; explicit fields win', async () => {
  const parsed = parsePacketMarkdown(BUILD_MD);
  assert.equal(parsed.title, 'Add a greeting file'); assert.equal(parsed.repo, 'example-user/demo'); assert.equal(parsed.model, 'opus');
  assert.deepEqual(parsed.paths, ['src/', 'tests/']); assert.equal(parsed.max_minutes, 45);
  assert.deepEqual(parsed.acceptance, ['src/hello.txt exists', 'tests pass']);
  assert.match(parsed.goal, /^Add src\/hello\.txt with a friendly greeting\.\nKeep it to one line\.\n\nNotes:\nThe owner prefers Spanish\.$/);
  const {dir, builds} = fixture(); mac(dir, {models: {claude: ['opus', 'sonnet']}});
  const {plan} = validatePlan({markdown: BUILD_MD, request_id: 'req-md-01', max_minutes: 20}, builds.builders());
  assert.equal(plan.model, 'opus'); assert.equal(plan.max_minutes, 20, 'explicit argument wins over the file'); assert.equal(plan.title, 'Add a greeting file');
  assert.throws(() => validatePlan({markdown: BUILD_MD.replace('model: opus', 'model: haiku'), request_id: 'req-md-02'}, builds.builders()), /not on the builder's model list/);
  assert.throws(() => validatePlan({markdown: BUILD_MD.replace('model: opus', 'model: x;rm -rf'), request_id: 'req-md-03'}, builds.builders()), /short model name/);
  const a = await builds.prepare({markdown: BUILD_MD, request_id: 'req-md-04'});
  const review = builds.review(builds.find(builds.read(), a.id));
  assert.match(review, /Claude Code \(opus\)/); assert.match(review, /\/buildnote [a-f0-9]{16} YOUR WORDS steers it/);
  assert.ok(!fs.existsSync(path.join(dir, 'queue', a.id + '.json')), 'not queued before approval');
  builds.approve(a.id, builds.find(builds.read(), a.id).hash);
  assert.equal(JSON.parse(fs.readFileSync(path.join(dir, 'queue', a.id + '.json'), 'utf8')).plan.model, 'opus', 'the relay hands the model to the builder');
});

test('0.31.0: live build — the question reaches the owner at once, /buildnote queues the answer, digests are throttled, /buildlog shows progress', async () => {
  const {dir, sent, builds, tick} = fixture(); mac(dir);
  const commands = [];
  registerBuilds({registerTool: () => {}, registerCommand: c => commands.push(c)}, builds, ctx => { if (!ctx.owner) throw new Error('Only the owner.'); });
  clearInterval(globalThis[Symbol.for('procurator.builds.sweep')]);
  const note = commands.find(c => c.name === 'buildnote'), log = commands.find(c => c.name === 'buildlog');
  const a = await builds.prepare(args); builds.approve(a.id, builds.find(builds.read(), a.id).hash);
  assert.match((await note.handler({owner: true, args: `${a.id} hurry`})).text, /notes reach the agent only while it is working/);
  const write = (rep) => fs.writeFileSync(path.join(dir, 'reports', a.id + '.json'), JSON.stringify({id: a.id, updated_at: Date.now(), builder: 'mac', ...rep}));
  const progress = (entries) => fs.appendFileSync(path.join(dir, 'progress', a.id + '.jsonl'), entries.map(e => JSON.stringify({at: Date.now(), ...e})).join('\n') + '\n');
  sent.length = 0;
  progress([{t: 'say', text: 'Reading the repo.'}, {t: 'tool', name: 'Edit', text: 'src/hello.txt'}]);
  write({status: 'running', progress_count: 2}); await builds.sweep();
  assert.equal(sent.length, 2, 'started notice and the first progress digest');
  const digest1 = sent.find(m => /▸ Edit/.test(m.message));
  assert.ok(digest1); assert.match(digest1.message, /▸ Edit src\/hello\.txt/); assert.match(digest1.message, new RegExp('/buildnote ' + a.id));
  progress([{t: 'say', text: 'Running tests.'}]); write({status: 'running', progress_count: 3}); await builds.sweep();
  assert.equal(sent.length, 2, 'no second digest within two minutes');
  tick(3 * 60000); await builds.sweep();
  assert.equal(sent.length, 3); assert.match(sent[2].message, /Running tests\./);
  // the agent asks
  progress([{t: 'question', text: 'English or Spanish?'}]); write({status: 'waiting_owner', question: 'English or Spanish?', progress_count: 4}); await builds.sweep(); await builds.sweep();
  assert.equal(sent.length, 4); assert.match(sent[3].message, /BUILD QUESTION — [a-f0-9]{16}/); assert.match(sent[3].message, /English or Spanish\?/); assert.match(sent[3].message, new RegExp('/buildnote ' + a.id + ' your answer'));
  assert.equal(builds.find(builds.read(), a.id).status, 'waiting_owner');
  assert.match((await note.handler({owner: false, args: `${a.id} Spanish`})).text, /Only the owner/);
  assert.match((await note.handler({owner: true, args: `${a.id} Spanish`})).text, /Answer sent to build/);
  const files = fs.readdirSync(path.join(dir, 'notes', a.id));
  assert.equal(files.length, 1); assert.match(files[0], /^\d{13}-[a-f0-9]{8}\.json$/);
  assert.equal(JSON.parse(fs.readFileSync(path.join(dir, 'notes', a.id, files[0]), 'utf8')).text, 'Spanish');
  const text = (await log.handler({owner: true, args: a.id})).text;
  assert.match(text, /waiting owner/); assert.match(text, /Waiting for you: English or Spanish\?/); assert.match(text, /❓ English or Spanish\?/); assert.match(text, /▸ Edit src\/hello\.txt/);
  const view = builds.status(a.id).build;
  assert.equal(view.question, 'English or Spanish?'); assert.equal(view.progress.length, 4); assert.equal(view.steer, `/buildnote ${a.id} YOUR WORDS`);
  // answered: the relay clears the question; the same question is not re-sent
  write({status: 'running', progress_count: 5}); await builds.sweep(); await builds.sweep();
  assert.equal(sent.filter(m => /BUILD QUESTION/.test(m.message)).length, 1);
  write({status: 'done', pr_url: 'https://github.com/example-user/demo/pull/9', files: ['src/hello.txt'], file_count: 1}); await builds.sweep();
  assert.match(sent.at(-1).message, /BUILD READY/);
  assert.match((await note.handler({owner: true, args: `${a.id} too late`})).text, /notes reach the agent only while it is working/);
});

test('0.32.0: verified PRs — review fields in the packet, verification in the status view and the BUILD READY message', async () => {
  const {dir, sent, builds} = fixture(); mac(dir);
  const parsed = parsePacketMarkdown(BUILD_MD.replace('model: opus', 'model: opus\nreview: codex\nreview_model: gpt-5.3-codex'));
  assert.equal(parsed.review, 'codex'); assert.equal(parsed.review_model, 'gpt-5.3-codex');
  assert.throws(() => validatePlan({...args, review: 'gemini'}, builds.builders()), /review must be auto/);
  const {plan} = validatePlan({...args, review: 'off'}, builds.builders());
  assert.equal(plan.review, 'off');
  const a = await builds.prepare({...args, review: 'off'});
  assert.match(builds.review(builds.find(builds.read(), a.id)), /no independent review/); assert.match(builds.review(builds.find(builds.read(), a.id)), /no second agent reviews it/);
  const b = await builds.prepare({...args, request_id: 'req-ver-02', title: 'Verified build'});
  assert.match(builds.review(builds.find(builds.read(), b.id)), /reviewed by the other agent/);
  builds.approve(b.id, builds.find(builds.read(), b.id).hash);
  const ver = {checks: [{n: 1, text: 'src/hello.txt exists', status: 'passed', output: ''}, {n: 2, text: 'says hola', status: 'failed', output: 'no hola yet'}],
    review: {verdict: 'approve', agent: 'codex', model: 'gpt-5.3-codex', summary: 'Small and correct.', issues: [{severity: 'low', file: 'src/hello.txt', text: 'Trailing newline.'}]},
    rounds: 1, unresolved: 'CHECKS', screenshots: 2, screenshot_note: '', passed: false};
  fs.writeFileSync(path.join(dir, 'reports', b.id + '.json'), JSON.stringify({id: b.id, updated_at: Date.now(), builder: 'mac', status: 'done', pr_url: 'https://github.com/example-user/demo/pull/12', files: ['src/hello.txt'], file_count: 1, tests: {status: 'passed', command: 'npm test'}, verification: ver}));
  sent.length = 0; await builds.sweep(); await builds.sweep();
  assert.equal(sent.filter(m => /BUILD READY/.test(m.message)).length, 0, '0.3.6: "ready" is not said of a build that is not verified');
  const ready = sent.find(m => m.message.startsWith('BUILD NOT VERIFIED — ' + b.id + '\n')).message;
  assert.match(ready, /Acceptance: 1\/2 checks passed — #2 failed/); assert.match(ready, /Review \(Codex, gpt-5.3-codex\): approve — Small and correct\./);
  assert.match(ready, /Screenshots: 2 in the PR/); assert.match(ready, /1 fix round\(s\) were sent back to Claude Code/); assert.match(ready, /Verification: NOT VERIFIED — open items \(checks\)/);
  const view = builds.status(b.id).build;
  assert.equal(view.verification.checks[1].status, 'failed'); assert.equal(view.verification.review.issues[0].file, 'src/hello.txt'); assert.equal(view.verification.passed, false);
});

test('0.3.6: the first line of the last message carries the verdict, by the same rule as the Verification line', async () => {
  const {testsOf} = await import('./builds.mjs');
  const {dir, builds} = fixture(); mac(dir);
  const a = await builds.prepare(args), r = builds.find(builds.read(), a.id), sha = 'a'.repeat(40);
  const ver = {checks: [], review: {verdict: 'approve', agent: 'codex', model: '', summary: 'Fine.', issues: []}, rounds: 0, unresolved: null, screenshots: 0, screenshot_note: '', passed: true, gaps: []};
  const rep = (over = {}, v = {}) => ({pr_url: 'https://github.com/example-user/demo/pull/7', pr_head: sha, builder: 'mac', files: ['a'], file_count: 1, tests: testsOf({status: 'passed', state: 'passed', commit: sha}), verification: {...ver, ...v}, summary: '', ...over});
  const both = x => { const t = builds.doneText(r, x).split('\n'); return [t[0].split(' — ')[0], /^Verification: verified/.test(t.find(l => l.startsWith('Verification: ')) ?? '')]; };
  assert.deepEqual(both(rep()), ['BUILD READY', true]);
  for (const x of [rep({}, {passed: false, gaps: ['Tests FAILED.']}), rep({pr_head: 'b'.repeat(40)}), rep({}, {review: {...ver.review, verdict: 'request_changes'}}), rep({tests: testsOf({status: 'not_run'})})])
    assert.deepEqual(both(x), ['BUILD NOT VERIFIED', false]);
  assert.equal(builds.doneText(r, rep({verification: null})).split('\n')[0], 'BUILD READY — ' + a.id, 'an old builder that verifies nothing makes no claim');
});

test('0.3.6: the assistant is told that only the owner can answer a build', async () => {
  const {dir, builds} = fixture(); mac(dir);
  const tools = [];
  registerBuilds({registerTool: f => tools.push(f), registerCommand: () => {}}, builds, () => {});
  clearInterval(globalThis[Symbol.for('procurator.builds.sweep')]);
  const out = JSON.parse((await tools[0]({agentId: 'main'}).execute('x', args)).content[0].text);
  assert.equal(out.status, 'awaiting_approval'); assert.match(out.questions, /only the owner's own command answers it: \/buildnote/); assert.match(out.questions, /do not offer to/);
  builds.approve(out.id, builds.find(builds.read(), out.id).hash);
  assert.match(builds.status(out.id).build.steer_by, /the owner only/);
});

test('0.3.7: what the owner answered stays with the build after it ended; one reminder while nobody answers', async () => {
  const {dir, sent, builds, tick} = fixture(); mac(dir);
  const a = await builds.prepare(args); builds.approve(a.id, builds.find(builds.read(), a.id).hash);
  const report = over => { fs.mkdirSync(path.join(dir, 'reports'), {recursive: true}); fs.writeFileSync(path.join(dir, 'reports', a.id + '.json'), JSON.stringify({id: a.id, builder: 'mac', updated_at: Date.now(), files: [], ...over})); };
  const log = entries => { fs.mkdirSync(path.join(dir, 'progress'), {recursive: true}); fs.writeFileSync(path.join(dir, 'progress', a.id + '.jsonl'), entries.map(([t, text]) => JSON.stringify({t, text, at: 1})).join('\n') + '\n'); };
  report({status: 'waiting_owner', question: 'How many places?'});
  sent.length = 0; await builds.sweep(); tick(19 * 60000); await builds.sweep();
  const about = w => sent.filter(m => m.message.startsWith(w + ' — ' + a.id)).length;
  assert.deepEqual([about('BUILD QUESTION'), about('BUILD STILL WAITING')], [1, 0]);
  tick(2 * 60000); await builds.sweep(); tick(30 * 60000); await builds.sweep();
  assert.deepEqual([about('BUILD QUESTION'), about('BUILD STILL WAITING')], [1, 1], 'once, not every look');
  assert.match(sent.at(-1).message, new RegExp('How many places\\?\\n\\nAnswer with: /buildnote ' + a.id));
  log([['question', 'How many places?'], ['note', '3 decimal places'], ['tool', 'x'], ['note', 'and keep it small'], ['question', 'Rename it?'], ['info', 'No answer from the owner in 60 min; the agent was told to use its judgement and finish.']]);
  report({status: 'done', pr_url: 'https://github.com/example-user/demo/pull/7', file_count: 1, summary: 'Rounded.'});
  await builds.sweep();
  const want = [{asked: 'How many places?', answered: '3 decimal places'}, {asked: null, answered: 'and keep it small'}, {asked: 'Rename it?', answered: null}];
  assert.deepEqual(builds.status(a.id).build.owner_said, want, 'the assistant can say what the owner decided');
  assert.equal(builds.status(a.id).build.steer, undefined);
  assert.match(sent.at(-1).message, /The agent asked: How many places\?\nYou decided: 3 decimal places\nYou wrote: and keep it small\nNot answered in time: Rename it\?/);
});

test('0.32.0: /buildfrom SLUG prepares the build from the BUILD.md the Composer saved; a missing packet is a clear error', async () => {
  const {dir, sent, builds} = fixture(); mac(dir);
  const commands = [];
  registerBuilds({registerTool: () => {}, registerCommand: c => commands.push(c)}, builds, ctx => { if (!ctx.owner) throw new Error('Only the owner.'); });
  clearInterval(globalThis[Symbol.for('procurator.builds.sweep')]);
  const from = commands.find(c => c.name === 'buildfrom');
  assert.match((await from.handler({owner: true, args: 'badge'})).text, /No BUILD\.md saved for "badge"/);
  assert.match((await from.handler({owner: true, args: '../x'})).text, /Use: \/buildfrom SLUG/);
  fs.writeFileSync(path.join(dir, 'packets', 'badge.md'), BUILD_MD);
  const text = (await from.handler({owner: true, args: 'badge'})).text;
  assert.match(text, /BUILD REVIEW sent for packet badge \(build [a-f0-9]{16}\)/);
  const review = sent.at(-1).message;
  assert.match(review, /Title: Add a greeting file/); assert.match(review, /Claude Code \(opus\)/);
  const job = builds.read().jobs.at(-1);
  assert.equal(job.mission, 'badge'); assert.equal(job.plan.model, 'opus');
  assert.match((await from.handler({owner: false, args: 'badge'})).text, /Only the owner/);
  const again = (await from.handler({owner: true, args: 'badge'})).text;
  assert.match(again, /BUILD REVIEW sent/, 'the same file re-sends the same review (same request id)');
  assert.equal(builds.read().jobs.length, 1);
});

test('0.43.0: honest results — per-test result, five states, a stale head, and verified only when tests passed', async () => {
  const {testsOf, testsLine, testsState} = await import('./builds.mjs');
  // a 1.5 builder's report keeps working
  assert.equal(testsLine(testsOf({status: 'passed', command: 'npm test'})), 'passed (npm test)');
  assert.equal(testsState(testsOf({status: 'timed_out'})), 'failed'); assert.equal(testsLine(testsOf({status: 'timed_out'})), 'TIMED OUT');
  assert.equal(testsLine(testsOf({status: 'not_run'})), 'none configured for this repo'); assert.equal(testsLine(null), 'none configured for this repo');
  // 1.6.0
  const full = testsOf({status: 'failed', state: 'failed', command: 'npm test', commit: 'a'.repeat(40), structured: true, counts: {total: 413, passed: 409, failed: 4, skipped: 0},
    failures: [{name: 'new one', message: 'boom', since: 'new'}, {name: 'old', message: '', since: 'base'}, {name: 'x'.repeat(500), since: 'yesterday'}],
    failure_counts: {new: 1, base: 2, unknown: 0}, flaky_count: 1, baseline: {status: 'failed', commit: 'b'.repeat(40), counts: {total: 412, passed: 410, failed: 2, skipped: 0}}});
  assert.equal(testsLine(full), 'FAILED — 1 new, 2 already failing before this change, 1 flaky (409 of 413 passed) (npm test)');
  assert.equal(full.failures[2].since, 'unknown'); assert.equal(full.failures[2].name.length, 160);
  assert.equal(testsOf({status: 'passed', commit: 'nope', failures: Array(50).fill({name: 'a', since: 'new'})}).commit, null);
  assert.equal(testsOf({status: 'failed', failures: Array(50).fill({name: 'a', since: 'new'})}).failures.length, 20);
  assert.equal(testsLine(testsOf({status: 'not_run', state: 'unavailable', command: './test.sh'})), 'could not run (./test.sh)');
  assert.equal(testsState(full, 'a'.repeat(40)), 'failed'); assert.equal(testsState(full, 'c'.repeat(40)), 'stale');
  assert.match(testsLine(full, 'c'.repeat(40)), /^STALE — the pull request moved past the tested commit aaaaaaa/);
  assert.equal(testsState(full, 'not a sha'), 'failed', 'a malformed head never makes a result stale');
  // verified needs the tests to have passed at the PR's head, whatever the builder said
  const lines = (v, t, head) => Builds.prototype.verificationLines.call({}, {checks: [], review: null, rounds: 0, unresolved: null, screenshots: 0, screenshot_note: '', gaps: [], ...v}, 'claude', t, head).at(-1);
  const passed = testsOf({status: 'passed', state: 'passed', commit: 'a'.repeat(40)});
  assert.equal(lines({passed: true}, passed, 'a'.repeat(40)), 'Verification: verified — the tests passed at this commit');
  assert.equal(lines({passed: true}, testsOf({status: 'not_run'})), 'Verification: NOT VERIFIED — Nothing was tested.', 'a 1.5 builder called this "all gates passed"');
  assert.equal(lines({passed: true}, passed, 'c'.repeat(40)), 'Verification: NOT VERIFIED — The pull request moved past the tested commit.');
  assert.equal(lines({passed: false, gaps: ['The reviewer could not run.']}, passed), 'Verification: NOT VERIFIED — The reviewer could not run.');
  // X-LAB packet 01: the messenger reads a run as the dashboard does (dashboard_builds.blocking)
  const rev = verdict => ({verdict, agent: 'claude', model: 'opus', summary: 'Reviewed.', issues: []});
  assert.equal(lines({passed: true, review: rev('approve')}, passed, 'a'.repeat(40)), 'Verification: verified — the tests passed at this commit and the review approved');
  assert.equal(lines({passed: true, review: rev('request_changes')}, passed, 'a'.repeat(40)), 'Verification: NOT VERIFIED — The review asked for changes.', 'an older builder said passed');
  assert.equal(lines({passed: true, gaps: ['The plan asks for 85% coverage but this box has no coverage command for the repo.']}, passed, 'a'.repeat(40)),
    'Verification: NOT VERIFIED — The plan asks for 85% coverage but this box has no coverage command for the repo.');
  assert.equal(lines({passed: false, review: rev('request_changes'), gaps: ['T4 the whole-diff review: the review asked for changes without listing any issue: Reviewed.']}, passed, 'a'.repeat(40)),
    'Verification: NOT VERIFIED — T4 the whole-diff review: the review asked for changes without listing any issue: Reviewed.', 'the builder\'s own reason, not a second one');
});

// ---------------------------------------------------------------- 0.44.0: dashboard actions, pinned commits, honest cancel
const {cut, questionId, clock} = await import('./builds.mjs');
const C1 = 'a'.repeat(40), C2 = 'b'.repeat(40);
const owner = (assertion) => ({principal: 'owner', method: assertion ? 'passkey' : 'session', ...(assertion ? {assertion} : {})});
const packet = dir => { fs.mkdirSync(path.join(dir, 'packets'), {recursive: true}); fs.writeFileSync(path.join(dir, 'packets', 'demo.md'), '---\nrepo: example-user/demo\n---\n# Add hello file\n## Goal\nAdd src/hello.txt that says hello.\n## Acceptance\n- src/hello.txt exists\n'); };

test('0.44.0: a contract-2 builder pins the starting commit into the plan and the approval code', async () => {
  const {dir, builds, sent} = fixture(); mac(dir, {contract: 2, heads: {'example-user/demo': {main: C1}}, heads_at: Date.now()});
  const a = await builds.prepare(args);
  const r = builds.find(builds.read(), a.id);
  assert.equal(r.plan.base_commit, C1);
  assert.match(sent.at(-1).message, /from main at aaaaaaaaaaaa/);
  builds.approve(a.id, r.hash);
  const q = JSON.parse(fs.readFileSync(path.join(dir, 'queue', a.id + '.json'), 'utf8'));
  assert.equal(q.version, 2); assert.equal(q.base_commit, C1);
  // an older worker: no pin, legacy queue packet, and the review says so
  const o = fixture(); mac(o.dir);
  const b = await o.builds.prepare(args);
  assert.equal(o.builds.find(o.builds.read(), b.id).plan.base_commit, undefined);
  assert.match(o.sent.at(-1).message, /newest commit when it starts/);
});

test('0.44.0: dashboard prepare → review data → passkey-bound approve; one queue entry; repeats return the first receipt', async () => {
  const {dir, builds, sent} = fixture(); mac(dir, {contract: 2, heads: {'example-user/demo': {main: C1}}, heads_at: Date.now()}); packet(dir);
  const p = await builds.ownerAction({request_id: 'prep-00001', kind: 'prepare', body: {packet: 'demo'}, owner: owner()});
  assert.ok(p.ok, JSON.stringify(p)); assert.equal(sent.length, 0, 'no Telegram review for a dashboard prepare');
  assert.equal(p.review.base_commit, C1); assert.equal(p.review.dashboard_approvable, true); assert.equal(p.review.builders[0].eligible, true);
  const body = {id: p.id, hash: p.review.hash, base_commit: C1};
  const noKey = await builds.ownerAction({request_id: 'appr-00000', kind: 'approve', body, owner: owner()});
  assert.match(noKey.error, /passkey confirmation/);
  const wrongBind = await builds.ownerAction({request_id: 'appr-00001', kind: 'approve', body, owner: owner({build: p.id, hash: 'f'.repeat(16), base_commit: C1})});
  assert.match(wrongBind.error, /passkey confirmation/);
  const ok = await builds.ownerAction({request_id: 'appr-00002', kind: 'approve', body, owner: owner({build: p.id, hash: p.review.hash, base_commit: C1})});
  assert.equal(ok.status, 'queued');
  const again = await builds.ownerAction({request_id: 'appr-00002', kind: 'approve', body, owner: owner({build: p.id, hash: p.review.hash, base_commit: C1})});
  assert.deepEqual(again, ok, 'a repeated click returns the first receipt');
  const twice = await builds.ownerAction({request_id: 'appr-00003', kind: 'approve', body, owner: owner({build: p.id, hash: p.review.hash, base_commit: C1})});
  assert.match(twice.error, /queued; nothing to approve/);
  assert.equal(fs.readdirSync(path.join(dir, 'queue')).length, 1);
});

test('0.44.0: a changed plan or starting commit cannot use the old approval', async () => {
  const {dir, builds} = fixture(); mac(dir, {contract: 2, heads: {'example-user/demo': {main: C1}}, heads_at: Date.now()}); packet(dir);
  const p = await builds.ownerAction({request_id: 'prep-00002', kind: 'prepare', body: {packet: 'demo'}, owner: owner()});
  const stale = await builds.ownerAction({request_id: 'appr-00010', kind: 'approve', body: {id: p.id, hash: p.review.hash, base_commit: C2}, owner: owner({build: p.id, hash: p.review.hash, base_commit: C2})});
  assert.equal(stale.conflict, true); assert.match(stale.error, /starting commit changed/); assert.equal(stale.current.base_commit, C1);
  const changed = await builds.ownerAction({request_id: 'appr-00011', kind: 'approve', body: {id: p.id, hash: '0'.repeat(16), base_commit: C1}, owner: owner({build: p.id, hash: '0'.repeat(16), base_commit: C1})});
  assert.equal(changed.conflict, true); assert.match(changed.error, /plan changed/);
  assert.equal(fs.readdirSync(path.join(dir, 'queue')).length, 0);
  // no pin → not approvable from the dashboard at all
  const o = fixture(); mac(o.dir); packet(o.dir);
  const q = await o.builds.ownerAction({request_id: 'prep-00003', kind: 'prepare', body: {packet: 'demo'}, owner: owner()});
  assert.equal(q.review.dashboard_approvable, false); assert.equal(q.review.builders[0].eligible, false);
  const r = await o.builds.ownerAction({request_id: 'appr-00012', kind: 'approve', body: {id: q.id, hash: q.review.hash, base_commit: ''}, owner: owner({build: q.id, hash: q.review.hash, base_commit: ''})});
  assert.match(r.error, /cannot be approved from the dashboard/);
});

test('0.44.0: answers name the open question; notes and cancel; standard edition and non-owner refused', async () => {
  const {dir, builds} = fixture(); mac(dir);
  const a = await builds.prepare(args); builds.approve(a.id, builds.find(builds.read(), a.id).hash);
  fs.writeFileSync(path.join(dir, 'claims', a.id + '.json'), '{}');
  fs.writeFileSync(path.join(dir, 'reports', a.id + '.json'), JSON.stringify({status: 'waiting_owner', builder: 'mac', question: 'Keep the old API?'}));
  await builds.sweep();
  assert.equal(builds.status(a.id).build.question_id, questionId('Keep the old API?'));
  const old = await builds.ownerAction({request_id: 'ans-000001', kind: 'answers', body: {id: a.id, question_id: 'x'.repeat(12), text: 'yes'}, owner: owner()});
  assert.equal(old.conflict, true);
  const ans = await builds.ownerAction({request_id: 'ans-000002', kind: 'answers', body: {id: a.id, question_id: questionId('Keep the old API?'), text: 'Yes, keep it.'}, owner: owner()});
  assert.equal(ans.state, 'answer_queued'); assert.equal(fs.readdirSync(path.join(dir, 'notes', a.id)).length, 1);
  const note = await builds.ownerAction({request_id: 'note-00001', kind: 'notes', body: {id: a.id, text: 'Also update the README.'}, owner: owner()});
  assert.equal(note.state, 'note_queued');
  const outOfDate = await builds.ownerAction({request_id: 'can-000001', kind: 'cancel', body: {id: a.id, expected_status: 'running'}, owner: owner()});
  assert.equal(outOfDate.conflict, true);
  const stop = await builds.ownerAction({request_id: 'can-000002', kind: 'cancel', body: {id: a.id}, owner: owner()});
  assert.equal(stop.status, 'cancel_requested');
  assert.match((await builds.ownerAction({request_id: 'x-00000001', kind: 'notes', body: {id: a.id, text: 'hi'}, owner: {principal: 'model'}}).catch(e => ({error: e.message}))).error, /Only the owner/);
  process.env.PROCURATOR_EDITION = 'standard';
  try { assert.equal((await builds.ownerAction({request_id: 'x-00000002', kind: 'cancel', body: {id: a.id}, owner: owner()})).edition, 'standard'); }
  finally { process.env.PROCURATOR_EDITION = 'x'; }
});

test('0.44.0: a stopped build stays stopped when a late "done" report arrives', async () => {
  const {dir, builds, sent} = fixture(); mac(dir);
  const a = await builds.prepare(args); builds.approve(a.id, builds.find(builds.read(), a.id).hash);
  fs.writeFileSync(path.join(dir, 'claims', a.id + '.json'), '{}');
  fs.writeFileSync(path.join(dir, 'reports', a.id + '.json'), JSON.stringify({status: 'running', builder: 'mac'}));
  await builds.sweep();
  builds.cancel(a.id);
  fs.writeFileSync(path.join(dir, 'reports', a.id + '.json'), JSON.stringify({status: 'done', builder: 'mac', pr_url: 'https://github.com/example-user/demo/pull/9'}));
  await builds.sweep();
  const r = builds.find(builds.read(), a.id);
  assert.equal(r.status, 'cancelled'); assert.equal(r.lateResult, 'done');
  assert.match(sent.at(-1).message, /already opened .*pull\/9.*NOT verified/);
});

test('0.44.0: long text is cut at a sentence; times are in the owner zone', () => {
  const s = 'First sentence is here. Second sentence follows it. ' + 'word '.repeat(200);
  assert.equal(cut(s, 60), 'First sentence is here. Second sentence follows it. …'.replace(' …', ' …'));
  assert.equal(cut('short', 60), 'short');
  assert.ok(!cut('x'.repeat(50) + ' ' + 'y'.repeat(50), 60).includes('y'));
  assert.match(clock(Date.UTC(2026, 10, 21, 17, 5)), /^12:05 PM$/);
});

// ------------------------------------------------------------------ PROCURATOR-X 0.2.0: master runs (master.mjs)
const M = await import('./master.mjs');
const EXAMPLE = (() => { try { return fs.readFileSync(path.join(path.dirname(fileURLToPath(import.meta.url)), '..', '..', 'config', 'MASTER.example.md'), 'utf8'); } catch { return null; } })();
const MD = `---
repo: example-user/demo
builder: workbench
---
# Greet in Spanish

## Goals
- g1: src/hello.txt greets the reader in Spanish (it says hola).

## Checks
### g1 01-hola
\`\`\`sh
grep -q hola src/hello.txt
\`\`\`

## Scope
- may change: src/
- never change: README.md

## Limits
- share: 40%
- quiet: 22:00-06:00
- cycles: 30
`;
const workbench = machine('workbench', 'Workbench');

test('X 0.2.0: MASTER.md parses like the box parses it, and bad plans are refused before anyone approves them', {skip: !EXAMPLE}, () => {
  const p = M.parseMasterMarkdown(EXAMPLE);
  assert.equal(p.repo, 'example-org/x-fixture'); assert.equal(p.builder, 'workbench'); assert.equal(p.model, 'sonnet');
  assert.deepEqual(p.master.goals.map(g => g.id), ['g1', 'g2']);
  assert.deepEqual(p.master.checks.map(c => `${c.goal}-${c.name}`), ['g1-01-arithmetic', 'g1-02-zero', 'g2-01-cli', 'g2-02-bad-input']);
  assert.match(p.master.checks[1].script, /^python3 - <<'PY'\nfrom app import calc/);
  assert.deepEqual(p.master.paths, ['app/', 'tests/']); assert.deepEqual(p.master.frozen, ['.github/', 'LICENSE']);
  const n = M.normalizeMaster(p.master);
  assert.equal(n.limits.cycle_minutes, 20); assert.equal(n.limits.quiet, ''); assert.equal(n.rigor.passes, 2); assert.equal(n.rigor.coverage, null);
  assert.throws(() => M.normalizeMaster({goals: [{id: 'g1', text: 'short'}]}), /10 to 600/);
  assert.throws(() => M.normalizeMaster({goals: [{id: 'g1', text: 'a long enough goal'}, {id: 'g2', text: 'another long goal'}], checks: [{goal: 'g1', name: '01-x', script: 'true'}]}), /g2 has none/);
  assert.throws(() => M.normalizeMaster({...n, limits: {share: 500}}), /share must be a number from 10 to 100/);
  assert.throws(() => M.normalizeMaster({...n, limits: {quiet: '9-5'}}), /HH:MM-HH:MM/);
});

test('X 0.2.0: a master run needs a contract-3 builder; its review says what approval covers; /buildapprove queues it pinned', async () => {
  const {dir, sent, builds} = fixture(); mac(dir, {contract: 2});
  await assert.rejects(builds.prepare({master_markdown: MD, request_id: 'master-0001'}), /No builder can run master runs yet/);
  workbench(dir, {contract: 3, heads: {'example-user/demo': {main: 'a'.repeat(40)}}, heads_at: Date.now()});
  const out = await builds.prepare({master_markdown: MD, request_id: 'master-0001'});
  assert.equal(out.status, 'awaiting_approval');
  const review = sent.at(-1).message;
  for (const want of ['MASTER RUN REVIEW — ' + out.id, 'from main at aaaaaaaaaaaa', 'Claude Code on your plan', '• g1: src/hello.txt greets', 'Goal checks (yours, frozen from approval): g1-01-hola',
    'Never: .procurator/master/, README.md', 'at most 40% of each 5-hour window', 'quiet 22:00-06:00', '30 cycles', 'ONE draft pull request', `/buildapprove ${out.id} `])
    assert.ok(review.includes(want), 'review lacks: ' + want + '\n' + review);
  const r = builds.find(builds.read(), out.id);
  assert.equal(r.plan.kind, 'master'); assert.equal(r.plan.builder, 'workbench'); assert.equal(r.plan.max_minutes, 30); assert.equal(r.plan.base_commit, 'a'.repeat(40));
  builds.approve(out.id, r.hash);
  const q = JSON.parse(fs.readFileSync(path.join(dir, 'queue', out.id + '.json'), 'utf8'));
  assert.equal(q.version, 2); assert.equal(q.plan.master.checks[0].script, 'grep -q hola src/hello.txt\n');
  const tool = (await import('./builds.mjs'));
  assert.ok(tool.addon.capabilityLines().some(l => l.includes('master_prepare')));
});

test('X-LAB packet 09: an enrolled run\'s lab requests reach the controller with commits only; others are refused', async () => {
  for (const enrolled of [true, false]) {
    const {dir, sent, builds} = fixture(); workbench(dir, {contract: 3});
    const md = enrolled ? MD + '\n## Rigor\n- lab: required\n' : MD;
    const out = await builds.prepare({master_markdown: md, request_id: enrolled ? 'master-lab01' : 'master-lab02'});
    assert.equal(builds.find(builds.read(), out.id).plan.master.rigor.lab, enrolled ? 'required' : 'off');
    assert.equal(sent.some(m => m.message.includes('The plan asks for the lab, which is not available in this preview: this run hands off a draft that is NOT verified')), enrolled,
                 'the plan the owner approves says the lab is not in this preview (X 0.3.0)');
    builds.approve(out.id, builds.find(builds.read(), out.id).hash);
    const asked = [];
    // S02: the positive mock is a protocol-2 answer whose final block the controller resolved for this run, project, base and head.
    const final = a => ({protocol: 'procurator-x/lab@2', kind: 'final', ref: 'f'.repeat(16), verdict: 'VERIFIED', run: a.run, project: a.repo, base: a.base, head: a.candidate, plan: '1'.repeat(16), config: '2'.repeat(16)});
    builds.orchestrate = async a => { asked.push(a); return {lab: {candidate: a.candidate, verdict: 'VERIFIED', receipt: 'e'.repeat(16), final: final(a)}, incidents: [], other: [], repairs: {}, protocol: 'procurator-x/lab@2'}; };
    fs.writeFileSync(path.join(dir, 'claims', out.id + '.json'), '{}');
    fs.writeFileSync(path.join(dir, 'reports', out.id + '.json'), JSON.stringify({status: 'running', builder: 'workbench', summary: ''}));
    const data = JSON.stringify({candidate: 'c'.repeat(40), base: 'not a sha', round: 2, repaired: ['inc-' + 'a'.repeat(16), '../../etc'], journal: 'secret'});
    fs.writeFileSync(path.join(dir, 'progress', out.id + '.jsonl'), [{t: 'info', name: 'master:need', text: JSON.stringify({r: 'dddd0004', k: 'lab'})},
      {t: 'info', name: 'master:data', text: 'dddd0004:1/1:' + data}].map(l => JSON.stringify({at: Date.now(), ...l})).join('\n') + '\n');
    await builds.sweep();
    const notes = fs.readdirSync(path.join(dir, 'notes', out.id)).map(f => JSON.parse(fs.readFileSync(path.join(dir, 'notes', out.id, f), 'utf8')).text);
    if (enrolled) {
      assert.deepEqual(asked, [{kind: 'lab', run: out.id, repo: 'example-user/demo', candidate: 'c'.repeat(40), base: null, round: 2, repaired: ['inc-' + 'a'.repeat(16)]}]);
      assert.ok(notes[0].startsWith('ORCH dddd0004 ') && notes[0].length <= 2000, notes[0]);
      const back = JSON.parse(notes[0].slice('ORCH dddd0004 '.length));
      assert.deepEqual(back.lab.final, final(asked[0]), 'the final block reaches the box unchanged');
      assert.equal(back.lab.final.run, out.id); assert.equal(back.lab.final.project, 'example-user/demo');
    } else {
      assert.deepEqual(asked, [], 'a run that is not enrolled never reaches the lab');
      assert.match(notes[0], /^ORCH dddd0004 \{"error":"this run is not enrolled in the lab"\}$/);
    }
  }
});

test('S02: the largest lab answer the controller sends fits the relay note unchanged, and its final block is never cut', () => {
  const long = n => ({id: 'inc-' + n.toString(16).padStart(16, '0'), status: 'open', title: 'T'.repeat(60), paths: ['src/'], detail: 'D'.repeat(120)});
  const final = {protocol: 'procurator-x/lab@2', kind: 'final', ref: 'f'.repeat(16), verdict: 'VERIFIED', run: 'd'.repeat(16), project: 'example-user/demo',
                 base: 'b'.repeat(40), head: 'c'.repeat(40), plan: '1'.repeat(16), config: '2'.repeat(16)};
  for (const a of [{lab: {candidate: 'c'.repeat(40), verdict: 'VERIFIED', receipt: 'e'.repeat(16), final}, incidents: [], other: [], repairs: {['inc-' + 'a'.repeat(16)]: 'verified'}, protocol: final.protocol},
                   {lab: {candidate: 'c'.repeat(40), verdict: 'NEEDS_CHANGES', receipt: 'e'.repeat(16), why: 'W'.repeat(160)}, incidents: [1, 2, 3].map(long), other: [], repairs: {}, protocol: final.protocol}]) {
    const note = M.fitNote('abcd0123', a);
    assert.ok(note.length <= 2000);
    assert.deepEqual(JSON.parse(note.slice('ORCH abcd0123 '.length)), a, 'a lab answer within the limit is relayed as it is');
  }
});

test('S02: the messenger and the dashboard show the box\'s T7 reason and tested commit as its report has them', () => {
  const {dir, builds} = fixture(); workbench(dir, {contract: 3});
  const tested = 'c'.repeat(40), id = 'd'.repeat(16);
  const gap = 'T7 the lab: the final receipt is for another run (eeeeeeeeeeeeeeee, not dddddddddddddddd)';
  const rep = {status: 'done', builder: 'workbench', pr_url: 'https://github.com/example-user/demo/pull/7', pr_head: tested,
    summary: `Master run done, NOT VERIFIED (blocked): ${gap}; 0 of the 2 rigor passes in a row that the plan asks for were clean.. 2 cycles (2 kept, 0 discarded), 0 min of agent time.`,
    message: 'Master run done: draft pull request opened, NOT VERIFIED',
    tests: {status: 'passed', state: 'passed', commit: tested, command: './test.sh', counts: {total: 1, passed: 1, failed: 0, skipped: 0}},
    verification: {checks: [{n: 1, text: 'g1-01-hola.sh', status: 'passed', output: ''}], review: {verdict: 'approve', agent: 'claude', model: 'opus', summary: 'The change meets the goals.', issues: []},
      rounds: 2, unresolved: null, screenshots: 0, screenshot_note: '', passed: false, gaps: [gap, '0 of the 2 rigor passes in a row that the plan asks for were clean.']}};
  fs.writeFileSync(path.join(dir, 'reports', id + '.json'), JSON.stringify(rep));
  const view = builds.report(id);
  assert.deepEqual(view.verification.gaps, rep.verification.gaps, 'the dashboard input keeps the box\'s reasons');
  assert.equal(view.verification.passed, false);
  assert.equal(view.tests.commit, tested); assert.equal(view.pr_head, tested);
  const text = builds.doneText({id, plan: {title: 'Greet in Spanish', repo: 'example-user/demo', agent: 'claude'}, builder: 'workbench'}, view);
  assert.ok(text.includes('Verification: NOT VERIFIED — ' + gap), text);
  assert.ok(text.includes(gap + '; 0 of the 2'), 'the summary the owner reads names the same reason');
  assert.doesNotMatch(text, /STALE/, 'the pull request head is the tested commit');
});

test('X 0.2.0: the box\'s orchestrator requests are answered as notes; parked objectives and the day reach the owner; commands become notes', async () => {
  const {dir, sent, builds, tick} = fixture(); workbench(dir, {contract: 3});
  const out = await builds.prepare({master_markdown: MD, request_id: 'master-0002'});
  builds.approve(out.id, builds.find(builds.read(), out.id).hash);
  const asked = [];
  builds.orchestrate = async a => { asked.push(a); return a.kind === 'review' ? {verdict: 'request_changes', summary: 'x'.repeat(300), issues: Array.from({length: 12}, (_, i) => ({severity: 'medium', file: 'src/a.py', text: 'issue ' + i + ' ' + 'y'.repeat(200)}))} : a.kind === 'digest' ? {text: 'Two cycles kept.'} : {pick: 'o1', brief: 'Start with the file.', usage: {input: 5}}; };
  const state = 'MASTER-STATE ' + JSON.stringify({v: 1, ph: 'cycles', c: 2, k: 1, x: 1, cp: 0, gp: [0, 1], sl: 0, why: '', am: 12.5, ab: 150, o: [['o1', 'o', 1, 'Say hola'], ['o2', 'p', 3, 'Add bye']]});
  const prog = lines => fs.writeFileSync(path.join(dir, 'progress', out.id + '.jsonl'), lines.map(l => JSON.stringify({at: Date.now(), ...l})).join('\n') + '\n');
  fs.writeFileSync(path.join(dir, 'claims', out.id + '.json'), '{}');
  fs.writeFileSync(path.join(dir, 'reports', out.id + '.json'), JSON.stringify({status: 'running', builder: 'workbench', summary: state}));
  const diff = 'diff --git a/src/hello.txt b/src/hello.txt\n+hola\n'.repeat(20);
  const parts = diff.match(/[\s\S]{1,340}/g);
  prog([{t: 'result', name: 'master:cycle', text: 'Cycle 1 (o1): kept.'},
    {t: 'info', name: 'master:need', text: JSON.stringify({r: 'aaaa0001', k: 'pick'})}, {t: 'info', name: 'master:data', text: 'aaaa0001:1/1:' + JSON.stringify({ready: ['o1']})},
    {t: 'info', name: 'master:need', text: JSON.stringify({r: 'bbbb0002', k: 'review'})}, ...parts.map((p, i) => ({t: 'info', name: 'master:data', text: `bbbb0002:${i + 1}/${parts.length}:${p}`})),
    {t: 'info', name: 'master:need', text: JSON.stringify({r: 'cccc0003', k: 'review'})}, {t: 'info', name: 'master:data', text: 'cccc0003:1/2:first half only'},
    {t: 'question', name: 'master:park', text: 'o2: Should bye.txt be in English or Spanish?'}]);
  await builds.sweep();
  const notes = () => fs.readdirSync(path.join(dir, 'notes', out.id)).sort().map(f => JSON.parse(fs.readFileSync(path.join(dir, 'notes', out.id, f), 'utf8')).text);
  let n = notes();
  assert.equal(n.length, 2, 'the incomplete request waits for its second half');
  assert.match(n[0], /^ORCH aaaa0001 \{"pick":"o1","brief":"Start with the file."\}$/, 'usage stays on the droplet');
  assert.ok(n[1].startsWith('ORCH bbbb0002 ') && n[1].length <= 2000); assert.ok(JSON.parse(n[1].slice(14)).issues.length < 12, 'shortened to fit, still valid JSON');
  assert.equal(asked[1].diff, diff, 'the diff is put back together exactly');
  assert.deepEqual(asked[0].ready, ['o1']); assert.equal(asked[0].objectives[1].status, 'parked'); assert.deepEqual(asked[0].journal, ['Cycle 1 (o1): kept.']);
  assert.ok(sent.some(m => m.message.startsWith('MASTER RUN QUESTION — ' + out.id) && m.message.includes(`/masteranswer ${out.id} o2 YOUR ANSWER`)));
  const before = sent.length;
  await builds.sweep();
  assert.equal(notes().length, 2, 'each request is answered once'); assert.equal(sent.length, before, 'the question is sent once');
  tick(3 * 60000); await builds.sweep();
  assert.match(notes()[2], /^ORCH cccc0003 \{"error":"part of the request was lost on the way"\}$/);
  assert.ok(!sent.some(m => /^Build .* · Claude Code on/.test(m.message)), 'no two-minute progress digests for a master run');
  tick(24 * 3600000); await builds.sweep();
  assert.ok(sent.some(m => m.message.startsWith(`Master run ${out.id} · Greet in Spanish — the day:\nTwo cycles kept.`)));
  assert.ok(sent.some(m => m.message.startsWith(`Reminder: master run ${out.id}`) && m.message.includes('o2 Add bye')));
  assert.match(builds.masterStatus(out.id), /building · cycle 2 \(1 kept, 1 discarded\) · goal checks 0\/1/);
  assert.equal(builds.progress(out.id, 50).filter(e => e.name === 'master:data').length, 0, 'orchestrator traffic stays out of /buildlog');
  builds.control(out.id, 'CONTROL: pause');
  assert.equal(notes().at(-1), 'CONTROL: pause');
  const plain = await builds.prepare({...args, request_id: 'plain-00001'}).catch(() => null);
  if (plain) assert.throws(() => builds.control(plain.id, 'CONTROL: pause'), /not a master run/);
  const view = builds.status(out.id).build;
  assert.equal(view.kind, 'master'); assert.equal(view.master.checks_total, 1); assert.equal(view.summary, undefined);
});

test('X 0.2.0: fitNote never sends a note over 2,000 characters or broken JSON', () => {
  const s = M.fitNote('abcd1234', {verdict: 'approve', summary: 'z'.repeat(5000), issues: []});
  assert.ok(s.length <= 2000); assert.equal(JSON.parse(s.slice(14)).verdict, 'approve');
});
