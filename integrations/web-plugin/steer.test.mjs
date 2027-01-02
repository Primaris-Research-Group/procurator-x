// X 0.3.13: what a tester sent to a master run in one afternoon (Dec 26 2026), in the same order. None of them got
// through then; each one does now, or is told what is missing and which line to send.
import {test} from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
process.env.PROCURATOR_EDITION = 'x';
const {Builds, registerBuilds} = await import('./builds.mjs');
const S = await import('./steer.mjs');
const i18n = await import('./i18n.mjs').catch(() => null);
const reads = i18n && i18n.tr('BUILD REVIEW — a', 'es') !== 'BUILD REVIEW — a';
// What the gateway does to a message on its way to Telegram (OpenClaw 2026.10.9, sanitizeForPlainText): one word in angle brackets stays, unless
// it is the name of an HTML element; two or more words go.
const gatewayDrops = t => t.replace(/<\/?[a-z][a-z0-9_.:-]*(?=[\s/>])[^>]*>/gi, m => /^<[a-z][\w.:-]*>$/i.test(m) && !/^<(?:title|p|b|i|a|div|code|details|summary)>$/i.test(m) ? m : '');
const OLD_STALL = id => `Master run ${id} made no progress in 5 cycles. Last: Cycle 62 (o10): kept. Steer it with /buildnote ${id} <what to try>, then /mastercontinue ${id}. If a goal check itself is wrong or broken, have the checks redrafted: /masterredraft ${id} <what is wrong>. Or stop it: /buildcancel ${id}`;
const ASKS = 'o10: ¿Da por cumplido o10 y continúa con o11? No he cambiado nada: docs/guia/k-cobertura.md ya tiene la matriz como «Planificado».';

async function longRun({version = '1.8.9', runs = 1, copies = false} = {}) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'steer-')), sent = [], asked = [];
  for (const d of ['builders', 'progress', 'reports', 'claims']) fs.mkdirSync(path.join(dir, d), {recursive: true});
  fs.writeFileSync(path.join(dir, 'builders', 'workbench.json'), JSON.stringify({name: 'workbench', label: 'Workbench', seen_at: Date.now(), repos: ['example-user/demo'], agents: {claude: true}, branches: {}, contract: 3, version}));
  const gateway = async (method, params) => { if (method === 'send') sent.push(params.message); return method === 'sessions.describe' ? {session: {deliveryContext: {channel: 'telegram', to: '100000001', accountId: 'default'}}} : {}; };
  const builds = new Builds(dir, gateway, () => Date.now());
  if (copies) builds.ownerMessage = async (text, copy) => { asked.push({text, copy}); return true; };
  const ids = [];
  for (let k = 0; k < runs; k++) {
    const out = await builds.prepare({master_markdown: `---\nrepo: example-user/demo\n---\n# Field guide ${k + 1}\n## Goals\n- f: the index links every document\n## Checks\n### f 01-indice\n\`\`\`sh\ntrue\n\`\`\`\n`, request_id: 'req-steer-000' + k});
    builds.approve(out.id, builds.find(builds.read(), out.id).hash);
    fs.writeFileSync(path.join(dir, 'claims', out.id + '.json'), '{}'); ids.push(out.id);
  }
  const id = ids[0];
  const objectives = [['o9', 'd', 0, 'Pendientes'], ['o10', 'p', 0, 'Cobertura'], ['o11', 'o', 0, 'Tabla de campos'], ['o12', 'o', 0, 'Enlaces']];
  const report = (extra = {}, o = objectives, of = id) => fs.writeFileSync(path.join(dir, 'reports', of + '.json'), JSON.stringify({status: 'waiting_owner', builder: 'workbench', question: OLD_STALL(of),
    summary: 'MASTER-STATE ' + JSON.stringify({v: 1, ph: 'cycles', c: 63, k: 40, x: 23, cp: 0, gp: [3, 6], sl: 0, why: '', am: 9, ab: 150, o}), updated_at: Date.now(), ...extra}));
  const progress = list => fs.writeFileSync(path.join(dir, 'progress', id + '.jsonl'), list.map(e => JSON.stringify({at: Date.now(), ...e})).join('\n') + '\n');
  ids.forEach(x => report({}, objectives, x)); progress([{t: 'question', name: 'master:park', text: ASKS}]);
  const cmds = {}, tools = {}, KEY = Symbol.for('procurator.builds.sweep');
  registerBuilds({registerCommand: c => { cmds[c.name] = c; }, registerTool: f => { const t = f({agentId: 'main'}); if (t) tools[t.name] = t; }}, builds, () => {});
  clearInterval(globalThis[KEY]);
  await builds.sweep();
  let seen = 0;
  const all = () => { try { const d = path.join(dir, 'notes', id); return fs.readdirSync(d).sort().map(n => JSON.parse(fs.readFileSync(path.join(d, n))).text); } catch { return []; } };
  return {dir, id, ids, sent, asked, builds, report, progress, tools, run: async line => { const [, name, args] = /^\/(\S+)\s*([\s\S]*)$/.exec(line); return (await cmds[name].handler({args})).text; },
    fresh: () => { const a = all(), out = a.slice(seen); seen = a.length; return out; }};
}

test('no message of a run loses words at the gateway, also when the box is an older one', async () => {
  const f = await longRun({version: '1.8.5'});
  const stall = f.sent.find(m => m.includes('needs you')), park = f.sent.find(m => m.includes('MASTER RUN QUESTION'));
  assert.ok(stall && park);
  assert.match(gatewayDrops(OLD_STALL(f.id)), new RegExp(`/buildnote ${f.id} , then`), 'what she read on Dec 26');
  for (const m of [...f.sent, await f.run('/masterstatus ' + f.id), await f.run('/buildlog ' + f.id)]) assert.equal(gatewayDrops(m), m);
  assert.ok(stall.includes(`/buildnote ${f.id} ‹what to try›, then`));
  assert.ok(park.includes(`If it is done, send: /masteranswer ${f.id} o10 done\nTo answer in your own words: /masteranswer ${f.id} o10 YOUR ANSWER`), park);
  assert.equal(S.showTags('see <https://example.com/a> and a < b, 3 > 2, <title>, </div>'), 'see <https://example.com/a> and a < b, 3 > 2, ‹title›, ‹/div›');
  const src = ['./builds.mjs', './master.mjs', './steer.mjs'].map(p => fs.readFileSync(new URL(p, import.meta.url), 'utf8').split('\n').filter(l => !/^\s*\/\//.test(l)).join('\n')).join('\n');
  assert.deepEqual(src.match(/\/(?:build|master)[a-z]+ \$\{[^}]*\}(?: \$\{[^}]*\})?[^`'\n<]{0,6}<[a-z][^>\n]*>/g), null, 'no command of ours is shown with <a placeholder>');
});

test('a command without its words says what is missing, repeats the question and gives the line; nothing is sent to the box', async () => {
  const f = await longRun(); f.fresh();
  const line = `/masteranswer ${f.id} o10 done`;
  for (const typed of [`/masteranswer ${f.id} o10`, `/masteranswer ${f.id} o10 YOUR ANSWER`, `/masteranswer ${f.id} o10 SU RESPUESTA`, `/masteranswer ${f.id} o10 <su respuesta>`, '/masteranswer o10', `/masteranswer ${f.id}`, '/masteranswer']) {
    const r = await f.run(typed);
    assert.match(r, /^Nothing was sent: your answer is missing\./, typed);
    assert.ok(r.includes('¿Da por cumplido o10 y continúa con o11?') && r.includes(line), typed + '\n' + r);
  }
  const note = await f.run('/buildnote ' + f.id);
  assert.equal(note, `Nothing was sent: your message is missing. Write it after the id: /buildnote ${f.id} YOUR WORDS\nTo let the run go on without a message: /mastercontinue ${f.id}`);
  assert.match(await f.run(`/masterredraft ${f.id} WHAT IS WRONG`), /^Nothing was sent: say what is wrong/);
  assert.match(await f.run(`/masteranswer ${f.id} o9 sí`), /o9 is done already/);
  assert.match(await f.run(`/masteranswer ${f.id} o77 sí`), /has no objective o77/);
  assert.deepEqual(f.fresh(), []);
});

test('an answer arrives: with the id or without it, in her words, and "done" closes the objective', async () => {
  const f = await longRun(); f.fresh();
  assert.equal(await f.run(`/masteranswer ${f.id} o10 done`), `o10 accepted as done in master run ${f.id}; the run goes on with the next objective.`);
  assert.equal(await f.run('/masteranswer o10 Sí, hecho'), `o10 accepted as done in master run ${f.id}; the run goes on with the next objective.`);
  assert.match(await f.run('/masteranswer O10 Agregue el detalle de §8.2'), /^Answer for o10 sent/);
  assert.match(await f.run('/masteranswer Agregue el detalle'), /^Answer for o10 sent/, 'only one question is open');
  assert.match(await f.run(`/masteranswer ${f.id} o10 B`), /^Answer for o10 sent/, 'one letter is an answer');
  assert.deepEqual(f.fresh(), ['ANSWER o10 done', 'ANSWER o10 Sí, hecho', 'ANSWER o10 Agregue el detalle de §8.2', 'ANSWER o10 Agregue el detalle', 'ANSWER o10 B']);
  const old = await longRun({version: '1.8.5'});
  assert.match(await old.run(`/masteranswer ${old.id} o10 done`), /^Answer for o10 sent/, 'a builder before 1.8.9 does not close it, so that is not said');
});

test('/mastercontinue: a wrong id is named with the right line, an objective behind the id is taken next, words go to the agent', async () => {
  const f = await longRun(); f.fresh();
  const typo = f.id.slice(0, 3) + (f.id[3] === 'a' ? 'b' : 'a') + f.id.slice(3);           // one letter too many, like 0a1bd2c3d4e5f6071
  const r = await f.run(`/mastercontinue ${typo} o11`);
  assert.equal(r, `There is no run ${typo}. The one that is open is ${f.id} (Field guide 1). Nothing was done. Send this instead:\n/mastercontinue ${f.id} o11`);
  assert.deepEqual(f.fresh(), []);
  assert.match(await f.run(r.split('\n')[1]), /with o11 next/);
  assert.deepEqual(f.fresh(), ['CONTROL: next o11', 'CONTROL: continue']);
  assert.match(await f.run('/mastercontinue'), new RegExp('^Continuing master run ' + f.id)); assert.deepEqual(f.fresh(), ['CONTROL: continue']);
  assert.match(await f.run(`/mastercontinue ${f.id} Dé por cumplido o10 y siga`), /with your words for the agent/);
  assert.deepEqual(f.fresh(), ['Dé por cumplido o10 y siga', 'CONTROL: continue']);
  const parked = await f.run(`/mastercontinue ${f.id} o10`);
  assert.ok(parked.includes(`/masteranswer ${f.id} o10 done`)); assert.deepEqual(f.fresh(), ['CONTROL: continue']);
});

test('words for a run that stands still let it go on; while it waits for an answer they do not pass for one', async () => {
  const f = await longRun({version: '1.8.5'}); f.fresh();
  assert.equal(await f.run(`/buildnote ${f.id} Continúe con o11.`), `Master run ${f.id} goes on with your words within a minute.`);
  assert.deepEqual(f.fresh(), ['Continúe con o11.', 'CONTROL: continue']);
  f.report({question: `Master run ${f.id} is waiting for your answer: nothing else is left to do until then.\n${ASKS}`});
  const r = await f.run(`/buildnote ${f.id} Dé por cumplido o10.`);
  assert.match(r, /^Note kept for master run/); assert.ok(r.includes(`/masteranswer ${f.id} o10 done`));
  assert.deepEqual(f.fresh(), ['Dé por cumplido o10.']);
});

test('two open runs: none is guessed; an approval keeps its exact line', async () => {
  const f = await longRun({runs: 2}); f.fresh();
  for (const c of ['/mastercontinue', '/masteranswer o10 done', '/buildnote siga', '/masterpause']) assert.match(await f.run(c), /^Which run\? Put its id after the command: [a-f0-9]{16} \(Field guide 1\); [a-f0-9]{16} \(Field guide 2\)$/, c);
  assert.match(await f.run('/masterapprove ' + 'a'.repeat(16)), /^Send the entire line/);
  assert.match(await f.run('/mastercontinue 0123456789abcdef'), /No build with that id/);
  assert.deepEqual(f.fresh(), []);
  assert.equal(S.apart('0a1bd2c3d4e5f6071', '0a1b2c3d4e5f6071'), 1); assert.equal(S.apart('0a1b2c3d4e5f6071', '9f8e7d6c5b4a3928'), 4);
});

test('the assistant has the exact lines to give, and the status shows the open question', async () => {
  const f = await longRun();
  const b = JSON.parse((await f.tools.build_status.execute('1', {id: f.id})).content[0].text).build;
  assert.equal(b.owner_can_send.let_it_go_on, '/mastercontinue ' + f.id);
  assert.deepEqual(b.owner_can_send.questions, [{objective: 'o10', title: 'Cobertura', asks: ASKS.slice(5), if_it_is_done: `/masteranswer ${f.id} o10 done`, otherwise: `/masteranswer ${f.id} o10 YOUR ANSWER`}]);
  const st = await f.run('/masterstatus ' + f.id);
  assert.ok(st.includes('Waiting for your answer:\no10: ¿Da por cumplido o10') && st.includes(`Let it go on: /mastercontinue ${f.id}`), st);
  f.report({status: 'running', question: null}, [['o11', 'o', 0, 'Matriz']]); await f.builds.sweep();
  assert.equal(JSON.parse((await f.tools.build_status.execute('1', {id: f.id})).content[0].text).build.owner_can_send, undefined);
});

test('a line that can be sent as it is comes with a button that copies it', async () => {
  const f = await longRun({copies: true});
  const [park] = f.asked.filter(a => a.copy);
  assert.equal(park.copy, `/masteranswer ${f.id} o10 done`); assert.ok(park.text.includes(park.copy)); assert.ok(f.asked.some(a => !a.copy && a.text.includes('/buildapprove')), 'a review goes as before');
  const stall = `Master run ${f.id} made no progress in 5 cycles.\nIt works on o7: Resumen general\nLet it go on: /mastercontinue ${f.id}\n/buildcancel ${f.id} stops it for good.`;
  f.report({question: stall}); await f.builds.sweep();
  assert.equal(f.asked.at(-1).copy, '/mastercontinue ' + f.id);
});

test('an approved run behind one that works for days keeps its place; when the builder is free and takes nothing, it expires as before', async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'hold-')), sent = []; let now = Date.now();
  fs.mkdirSync(path.join(dir, 'builders'), {recursive: true});
  const box = busy => fs.writeFileSync(path.join(dir, 'builders', 'workbench.json'), JSON.stringify({name: 'workbench', label: 'Workbench', seen_at: now, repos: ['example-user/demo'], agents: {claude: true}, branches: {}, contract: 3, version: '1.8.9', busy}));
  const builds = new Builds(dir, async (method, params) => { if (method === 'send') sent.push(params.message); return {}; }, () => now);
  const approve = async n => { box(null); const out = await builds.prepare({repo: 'example-user/demo', title: 'Fase ' + n, goal: 'Add src/hello.txt that says hello.', acceptance: ['it exists'], request_id: 'req-hold-000' + n}); builds.approve(out.id, builds.find(builds.read(), out.id).hash); return out.id; };
  const first = await approve(1); now += 60000; const second = await approve(2);
  const queued = id => JSON.parse(fs.readFileSync(path.join(dir, 'queue', id + '.json'), 'utf8')), status = id => builds.find(builds.read(), id).status, was = queued(first);
  for (let h = 0; h < 60; h++) { now += 3600000; box('a'.repeat(16)); await builds.sweep(); }      // two and a half days behind another run
  assert.deepEqual([status(first), status(second)], ['queued', 'queued']);
  assert.ok(now - queued(first).approved_at < 24 * 3600000, 'the relay hands out nothing older'); assert.ok(queued(first).approved_at < queued(second).approved_at, 'in the order of the approvals');
  assert.equal(queued(first).first_approved_at, was.approved_at); assert.equal(queued(first).hash, was.hash); assert.deepEqual(queued(first).plan, was.plan);
  assert.equal(sent.filter(m => m.includes('waits its turn')).length, 2, 'told once each');
  for (let h = 0; h < 25; h++) { now += 3600000; box(null); await builds.sweep(); }
  assert.equal(status(first), 'expired'); assert.ok(fs.existsSync(path.join(dir, 'cancel', first)));
});

test('in Spanish: what the run says, what the commands answer; ids, commands and the agent\'s words stay', {skip: !reads && 'this PROCURATOR does not read an add-on\'s words'}, async () => {
  const f = await longRun(), id = f.id, es = t => i18n.tr(t, 'es');
  const stall = [`MASTER RUN ${id} needs you (Field guide 1):`, '', `Master run ${id} made no progress in 5 cycles.`, 'It works on o7: Resumen general', 'Still failing: c-01-rutas.sh (falta /payments)', 'Last cycles:',
    'Cycle 40 (o7): kept. Checks 1/6. He añadido la tabla de ejemplos.', 'Cycle 41 (o7): nothing changed. It calls itself complete, but c-01-rutas.sh still fails.', 'Cycle 42 (o7): discarded: no change', '', `Let it go on: /mastercontinue ${id}`,
    `Or tell it what to do; it goes on with your words: /buildnote ${id} YOUR WORDS`, `If a goal check itself is wrong: /masterredraft ${id} WHAT IS WRONG`, `/buildcancel ${id} stops it for good.`].join('\n');
  assert.equal(es(stall), [`LA EJECUCIÓN MAESTRA ${id} le necesita (Field guide 1):`, '', `La ejecución maestra ${id} no avanzó en 5 ciclos.`, 'Trabaja en o7: Resumen general', 'Todavía falla: c-01-rutas.sh (falta /payments)', 'Últimos ciclos:',
    'Ciclo 40 (o7): conservado. Comprobaciones 1/6. He añadido la tabla de ejemplos.', 'Ciclo 41 (o7): sin cambios. Se da por completo, pero c-01-rutas.sh todavía falla.', 'Ciclo 42 (o7): descartado: sin cambios', '', `Para que continúe: /mastercontinue ${id}`,
    `O dígale qué hacer; continúa con sus palabras: /buildnote ${id} SUS PALABRAS`, `Si una comprobación está mal: /masterredraft ${id} QUÉ ESTÁ MAL`, `/buildcancel ${id} la detiene definitivamente.`].join('\n'));
  const replies = [f.sent.find(m => m.includes('MASTER RUN QUESTION')), await f.run(`/masteranswer ${id} o10`), await f.run('/buildnote ' + id), await f.run(`/masteranswer ${id} o10 done`), await f.run(`/mastercontinue ${id} o11`), await f.run('/mastercontinue ' + id),
    await f.run('/mastercontinue ' + '0' + id), await f.run(`/buildnote ${id} siga`), await f.run(`/masteranswer ${id} o9 sí`), await f.run(`/masteranswer ${id} o77 sí`), await f.run(`/masterredraft ${id}`), await f.run(`/mastercontinue ${id} siga con cuidado`)];
  for (const t of replies) for (const l of es(t).split('\n')) assert.ok(!/\b(?:the|your|send|nothing|sent|answer|run|goes|missing|words|within)\b/i.test(l.replace(/\/\w+/g, '')), `still English: ${l}\n  of: ${t}`);
});

test('a run that ends on an error does not say that nothing was pushed: its work is on its branch', async () => {
  const f = await longRun();
  f.report({status: 'failed', message: 'Builder error: %d format: a real number is required, not str', branch: 'procurator/' + f.id});
  await f.builds.sweep();
  const said = f.sent.at(-1);
  assert.match(said, /BUILD FAILED/); assert.doesNotMatch(said, /Nothing was pushed/);
  assert.ok(said.includes(`What the run kept is on GitHub, on branch procurator/${f.id}. Details: /buildstatus ${f.id}`), said);
});

// X 0.3.16 (builder 1.8.14): the first change built wholly by a master run (Dec 30 2026). It waited 17 hours for the approval of a scope
// change. /masterstatus showed "To answer in your own words" and "Let it go on: /mastercontinue", and /mastercontinue answered "Continuing".
test('a run that waits for a scope change shows its approval line, whole, and never offers /mastercontinue', async () => {
  const f = await longRun({copies: true}); f.fresh();
  const code = S.apart && (await import('./master.mjs')).scopeDigest(f.id, ['bin/deploy-tests.py']);
  const why = 'the server check must copy docs/learning too';
  const waits = `Master run ${f.id} is waiting for your answer: nothing else is left to do until then.\nk6 asks to change files outside the plan: bin/deploy-tests.py. Why: ${why}\nTo allow exactly these files, send this line as it is:\n/masterapprove ${f.id} ${code}\nOr say what to do instead: /masteranswer ${f.id} k6 YOUR ANSWER`;
  const objectives = [['o1', 'd', 0, 'Questions'], ['k6', 'p', 0, 'Finish what needs bin/deploy-tests.py']];
  const state = wk => 'MASTER-STATE ' + JSON.stringify({v: 1, ph: 'cycles', c: 12, k: 5, x: 7, cp: 0, gp: [4, 4], sl: 0, why: '', am: 9, ab: 150, o: objectives, ...(wk ? {wk} : {})});
  f.progress([{t: 'info', name: 'master:scope-path', text: `${code} bin/deploy-tests.py`}, {t: 'question', name: 'master:scope', text: `k6 ${code} 1 ${why}`}]);
  for (const wk of ['answers', '']) {                                        // a box that says what it waits for, and an older one
    f.report({question: waits, summary: state(wk)}); await f.builds.sweep();
    const st = await f.run('/masterstatus ' + f.id), lines = st.split('\n');
    assert.ok(st.includes(`k6: It asks to change files outside the plan: bin/deploy-tests.py. Why: ${why}`), st);
    const at = lines.indexOf('To allow exactly these files, send this line as it is:');
    assert.equal(lines[at + 1], `/masterapprove ${f.id} ${code}`, 'alone on its line');
    assert.equal(lines[at + 2], `Or say what to do instead: /masteranswer ${f.id} k6 YOUR ANSWER`);
    assert.ok(!st.includes('mastercontinue') && st.includes('It goes on by itself when you have answered.'), st);
    const b = JSON.parse((await f.tools.build_status.execute('1', {id: f.id})).content[0].text).build.owner_can_send;
    assert.equal(b.let_it_go_on, undefined); assert.match(b.goes_on, /mastercontinue does nothing here/);
    assert.deepEqual(b.questions.map(q => [q.objective, q.to_allow_exactly_these_files, q.otherwise]), [['k6', `/masterapprove ${f.id} ${code}`, `/masteranswer ${f.id} k6 YOUR ANSWER`]]);
    const r = await f.run('/mastercontinue ' + f.id);
    assert.match(r, new RegExp(`^That was sent, but master run ${f.id} is not waiting for it\\. It goes on when each of these has its answer:`));
    assert.ok(r.includes(`\n/masterapprove ${f.id} ${code}\n`), r);
    assert.deepEqual(f.fresh(), ['CONTROL: continue'], 'the word still reaches the box');
  }
  assert.equal(f.asked.filter(a => a.text.includes('needs you')).at(-1).copy, `/masterapprove ${f.id} ${code}`, 'the waiting message has a button for the approval');
  assert.equal(f.asked.find(a => a.text.startsWith('SCOPE CHANGE'))?.copy, `/masterapprove ${f.id} ${code}`, 'and so has the SCOPE CHANGE message');
  assert.equal(await f.run(`/masterapprove ${f.id} ${code}`).then(t => /approved|allowed/i.test(t)), true);
  assert.ok(f.fresh().includes('CONTROL: approve-checks ' + code));
});

test('the status names the word that ends each kind of wait', async () => {
  const f = await longRun();
  const state = (wk, o = [['o1', 'o', 0, 'Questions']]) => 'MASTER-STATE ' + JSON.stringify({v: 1, ph: 'cycles', c: 30, k: 20, x: 10, cp: 0, gp: [4, 4], sl: 0, why: '', am: 9, ab: 150, o, wk});
  f.progress([]);
  f.report({question: `Master run ${f.id} reached its limit of 30 cycles (20 kept). Extend it: /masterextend ${f.id} cycles 50, or stop it: /buildcancel ${f.id}`, summary: state('extend')});
  let st = await f.run('/masterstatus ' + f.id);
  assert.ok(st.includes(`Give it more room: /masterextend ${f.id} cycles 50`) && !st.includes('mastercontinue'), st);
  f.report({question: `Master run ${f.id} has not started: the repository's tests did not finish on this workbench before anything was changed.\nMeasure again and go on: /mastercontinue ${f.id}`, summary: state('continue')});
  st = await f.run('/masterstatus ' + f.id);
  assert.ok(st.includes(`Let it go on: /mastercontinue ${f.id}`), st);
  assert.match(await f.run('/mastercontinue ' + f.id), new RegExp('^Continuing master run ' + f.id));
  f.report({question: `Master run ${f.id}: the planner drafted 2 goal check(s).`, summary: state('approve')});
  st = await f.run('/masterstatus ' + f.id);
  assert.ok(!st.includes('mastercontinue') && !st.includes('masterextend'), st);
  assert.equal(S.goesOnBy({wait: ''}, 'running', 'x'), ''); assert.equal(S.goesOnBy(null, 'waiting_owner', ''), 'continue');
});

test('in Spanish: the new lines', {skip: !reads && 'this PROCURATOR does not read an add-on\'s words (0.58.8 does)'}, () => {
  const id = '0123456789abcdef';
  assert.equal(i18n.tr(`To allow exactly these files, send this line as it is:\n/masterapprove ${id} a1b2c3d4e5f60718\nIt goes on by itself when you have answered.`, 'es'),
    `Para permitir exactamente estos archivos, envíe esta línea tal cual:\n/masterapprove ${id} a1b2c3d4e5f60718\nContinúa sola en cuanto usted responda.`);
  assert.equal(i18n.tr(`Master run ${id} has not started: the repository's tests did not finish on this workbench before anything was changed.\n\`make test\` was stopped after 902 s; the limit here is 900 s.\nMeasure again and go on: /mastercontinue ${id}`, 'es'),
    `La ejecución maestra ${id} no ha empezado: las pruebas del repositorio no terminaron en este workbench antes de cambiar nada.\n\`make test\` se detuvo a los 902 s; el límite aquí es de 900 s.\nMedir de nuevo y continuar: /mastercontinue ${id}`);
});
