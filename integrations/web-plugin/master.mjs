// PROCURATOR-X 0.2.0 (Dec 19 2026): master runs on the workbench box, the plugin side. builds.mjs keeps the build store;
// this module adds what is particular to a master run:
//   * MASTER.md -> a plan (parseMasterMarkdown, the same shape as the box's master.py parse_master_md) and its review text;
//   * the orchestrator: the box asks through the relay (progress lines master:need / master:data), the broker answers on
//     its own API key (master_orchestrate, master_orchestrator.py), and the answer goes back as a note "ORCH <r> <json>";
//   * parked questions (master:park) and the daily digest, as Telegram messages;
//   * /masterstatus /masterpause /masterresume /mastercontinue /masterextend /masteranswer /masterapprove /masterredraft.
// The box never holds an API key; the API key never leaves the control droplet.
import crypto from 'node:crypto';
// 0.3.11: reference files the owner sent with the plan (references.mjs).
import {referenceIds, referenceLines} from './references.mjs';
// 0.3.12: what the plan needs from the box (needs.mjs), and scope changes: the box asks to change files outside the plan, the owner
// approves exactly those paths with /masterapprove, the command (and the code over the content) that drafted goal checks have.
import {needsSaid, needsFound, fittest} from './needs.mjs';
// 0.3.13: what the owner reads when a run needs them, and what they can send back (steer.mjs).
import {runFor, openQuestions, answerLines, copyFor, readAnswer, ownWords, saysDone, atLeast, goesOnBy} from './steer.mjs';

const REPO = /^[A-Za-z0-9-]{1,39}\/[A-Za-z0-9._-]{1,100}$/;
const BRANCH = /^[A-Za-z0-9._/-]{1,100}$/;
const NAME = /^[a-z0-9-]{1,20}$/;
const MODEL = /^[A-Za-z0-9._:/-]{2,64}$/;
const GID = /^[a-z][a-z0-9-]{0,15}$/;
const CHECK_NAME = /^[a-z0-9][a-z0-9-]{0,40}$/;
const PATHSPEC = /^[A-Za-z0-9._/*-]{1,200}$/;
const QUIET = /^([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]):([0-5]\d)$/;
const TZNAME = /^(UTC|[A-Za-z_]+(?:\/[A-Za-z0-9_+-]+){1,2})$/;
const LIMITS = {share: [50, 10, 100], window_h: [5, 1, 24], max_cycles: [200, 1, 1000], max_days: [14, 1, 60], attempts: [3, 1, 10], stall: [5, 2, 50], cycle_minutes: [30, 5, 120]};
const RIGOR = {passes: [2, 1, 5], reruns: [3, 1, 5]};
const DAY = 24 * 3600000;
const digest = v => crypto.createHash('sha256').update(typeof v === 'string' ? v : JSON.stringify(v)).digest('hex').slice(0, 16);
const clean = (v, max) => String(v ?? '').replace(/[\u0000-\u0008\u000b-\u001f\u007f\u200b-\u200f\u2028\u2029\ufeff]/g, '').trim().slice(0, max);
export const INTERNAL = e => /^master:(need|data|scope-path)$/.test(e?.name ?? '');
export const checkTexts = m => (m?.checks?.length ? m.checks.map(c => c.script) : (m?.goals ?? []).map(g => g.text));
// 16 hex characters over the run and exactly these paths (master.py digest_scope).
export const scopeDigest = (run, paths) => crypto.createHash('sha256').update(run + '\n' + [...paths].sort().join('\n')).digest('hex').slice(0, 16);
const SCOPE = /^([a-z][a-z0-9-]{0,15}) ([a-f0-9]{16}) (\d{1,2}) ([\s\S]*)$/;
export const scopeWords = text => { const m = SCOPE.exec(String(text ?? '')); return m ? `${m[1]} asks to change files outside the plan: ${m[4]}` : String(text ?? ''); };
// What the box asked for: [{oid, digest, paths, why, at, whole}]. whole: every path arrived and the code is over exactly these.
export function scopeRequests(run, entries) {
  const out = [];
  for (const e of entries) {
    const m = e.name === 'master:scope' && e.t === 'question' && SCOPE.exec(e.text);
    if (!m) continue;
    const paths = [...new Set(entries.filter(p => p.name === 'master:scope-path' && p.text.startsWith(m[2] + ' ')).map(p => p.text.slice(17))
      .filter(p => PATHSPEC.test(p) && !p.split('/').includes('..') && !p.startsWith('/')))].sort();
    out.push({oid: m[1], digest: m[2], paths, why: clean(m[4], 300), at: e.at || 0, whole: paths.length === Number(m[3]) && scopeDigest(run, paths) === m[2]});
  }
  return out;
}

const bullets = lines => {
  const out = [];
  for (const line of lines) {
    const m = /^\s*[-*]\s+(.*\S)\s*$/.exec(line);
    if (m) out.push(m[1]);
    else if (out.length && /^ {2}/.test(line) && line.trim()) out[out.length - 1] += ' ' + line.trim();
  }
  return out;
};
const kv = lines => Object.fromEntries(bullets(lines).map(b => { const i = b.indexOf(':'); return i > 0 ? [b.slice(0, i).trim().toLowerCase(), b.slice(i + 1).trim()] : null; }).filter(Boolean));
const num = v => { const m = /-?\d+(?:\.\d+)?/.exec(String(v ?? '')); return m ? Number(m[0]) : null; };
const off = v => ['off', 'none', ''].includes(String(v ?? '').trim().toLowerCase());

// MASTER.md, the same format the box reads (master.py parse_master_md): front matter, "# title", ## Goals / Checks /
// Objectives / Scope / Rigor / Limits / Ask. See config/MASTER.example.md.
export function parseMasterMarkdown(md) {
  let text = String(md ?? '').replace(/\r\n?/g, '\n');
  if (text.length > 60000) throw new Error('MASTER.md is longer than 60,000 characters.');
  const front = {};
  if (text.startsWith('---\n')) {
    const end = text.indexOf('\n---', 4);
    if (end > 0) {
      for (const line of text.slice(4, end).split('\n')) { const i = line.indexOf(':'); if (i > 0) front[line.slice(0, i).trim().toLowerCase()] = line.slice(i + 1).trim().replace(/^["']|["']$/g, ''); }
      text = text.slice(end + 4);
    }
  }
  let title = '', cur = null, fence = false;
  const sections = {};
  for (const line of text.split('\n')) {
    if (line.trim().startsWith('```')) fence = !fence;
    if (!fence && line.startsWith('# ') && !title && cur === null) { title = line.slice(2).trim(); continue; }
    const h = !fence && /^##\s+(.+?)\s*$/.exec(line);
    if (h) { cur = h[1].trim().toLowerCase(); sections[cur] ??= []; continue; }
    if (cur !== null) sections[cur].push(line);
  }
  const goals = bullets(sections.goals ?? []).map((b, i) => { const m = /^([a-z][a-z0-9-]{0,15}|[A-Z]{1,4}\d{0,3})\s*:\s*(.+)$/.exec(b); return m ? {id: m[1].toLowerCase(), text: m[2].trim()} : {id: 'g' + (i + 1), text: b.trim()}; });
  const checks = [];
  let ck = null, buf = [], inFence = false;
  for (const line of sections.checks ?? []) {
    // 0.3.10: "### G1 01-x" is g1 (it was dropped without a word, and the plan then had no checks); what is not understood is an error.
    const h = !inFence && /^###\s+([A-Za-z][A-Za-z0-9-]{0,15})\s+([A-Za-z0-9][A-Za-z0-9-]{0,40})\s*$/.exec(line);
    if (h) { ck = {goal: h[1].toLowerCase(), name: h[2].toLowerCase(), script: ''}; continue; }
    if (!inFence && line.startsWith('###')) throw new Error(`## Checks: "${line.trim().slice(0, 80)}" is not a check heading. Write "### <goal id> <NN-name>", e.g. "### g1 01-tests", then the script in a \`\`\`sh block.`);
    if (line.trim().startsWith('```')) {
      if (!inFence && !ck) throw new Error('## Checks: a script has no "### <goal id> <NN-name>" heading before it.');
      if (inFence && ck) { ck.script = buf.join('\n').replace(/\s+$/, '') + '\n'; checks.push(ck); ck = null; }
      inFence = !inFence; buf = []; continue;
    }
    if (inFence) buf.push(line);
  }
  const objectives = bullets(sections.objectives ?? []).map((b, i) => {
    const m = /^(?:([a-z][a-z0-9-]{0,15})\s*)?(?:\[([^\]]*)\])?\s*:?\s*(.+)$/.exec(b);
    const body = (m ? m[3] : b).trim();
    const [t, ...rest] = body.split(/\s+[—–]\s+|\s+--\s+/);
    return {id: m?.[1] || 'o' + (i + 1), title: t.trim(), detail: rest.join(' — ').trim(), goals: (m?.[2] ?? '').split(',').map(x => x.trim().toLowerCase()).filter(Boolean), depends: []};
  });
  const scope = kv(sections.scope ?? []), rg = kv(sections.rigor ?? []), lm = kv(sections.limits ?? []);
  const split = v => String(v ?? '').split(/[,\s]+/).map(x => x.trim()).filter(Boolean);
  const rigor = {};
  if ('clean passes' in rg) rigor.passes = num(rg['clean passes']);
  if ('reruns' in rg) rigor.reruns = num(rg.reruns);
  if ('coverage' in rg) rigor.coverage = off(rg.coverage) ? null : num(rg.coverage);
  if ('mutation' in rg) rigor.mutation = off(rg.mutation) ? null : num(rg.mutation);
  if ('adversarial' in rg) rigor.adversarial = ['on', 'yes', 'true', '1'].includes(rg.adversarial.toLowerCase());
  if ('reviewer' in rg) rigor.reviewer = rg.reviewer.toLowerCase();
  if ('lab' in rg) rigor.lab = ['required', 'on', 'yes', 'true', '1'].includes(rg.lab.toLowerCase()) ? 'required' : 'off';   // packet 09
  const limits = {};
  for (const [k, n] of [['share', 'share'], ['window', 'window_h'], ['cycles', 'max_cycles'], ['days', 'max_days'], ['attempts', 'attempts'], ['stall', 'stall'], ['cycle minutes', 'cycle_minutes']])
    if (k in lm) limits[n] = num(lm[k]);
  if ('quiet' in lm) limits.quiet = ['off', 'none'].includes(lm.quiet.toLowerCase()) ? '' : lm.quiet.replace(/\s/g, '');
  for (const k of ['timezone', 'tz']) if (k in lm) limits.tz = lm[k];
  return {repo: front.repo ?? '', base: front.base ?? '', builder: front.builder ?? '', model: front.model ?? '', title: front.title || title, references: front.references ?? '', needs: front.needs ?? '',
    master: {goals, checks, objectives, paths: split(scope['may change']), frozen: split(scope['never change']), rigor, limits, ask: (sections.ask ?? []).join('\n').trim().slice(0, 2000)}};
}

const bounded = (v, [d, lo, hi], what) => {
  if (v === null || v === undefined || v === '') return d;
  if (typeof v !== 'number' || !Number.isFinite(v) || v < lo || v > hi) throw new Error(`${what} must be a number from ${lo} to ${hi}.`);
  return v;
};

// The plan's master object, checked like the box checks it (master.py normalize_spec); the box checks again.
export function normalizeMaster(m) {
  if (!m || typeof m !== 'object') throw new Error('The plan has no master section.');
  const goals = Array.isArray(m.goals) ? m.goals : [];
  if (goals.length < 1 || goals.length > 12) throw new Error('A master plan needs 1 to 12 goals (## Goals).');
  const ids = new Set();
  const gs = goals.map(g => {
    if (!g || !GID.test(String(g.id ?? '')) || ids.has(g.id)) throw new Error('Each goal needs its own short id (g1, g2, ...).');
    const t = clean(g.text, 700);
    if (t.length < 10 || t.length > 600) throw new Error(`Goal ${g.id}: describe the end state in 10 to 600 characters.`);
    ids.add(g.id); return {id: g.id, text: t};
  });
  const names = new Set();
  const checks = (Array.isArray(m.checks) ? m.checks : []).map(c => {
    if (!c || !ids.has(c.goal) || !CHECK_NAME.test(String(c.name ?? ''))) throw new Error('Each check names a goal of this plan and has a short name (### g1 01-name).');
    const s = String(c.script ?? '');
    if (!s.trim() || s.length > 4000) throw new Error(`Check ${c.goal} ${c.name}: the script must be 1 to 4000 characters.`);
    const f = `${c.goal}-${c.name}.sh`;
    if (names.has(f)) throw new Error(`Two checks are both called ${f}.`);
    names.add(f); return {goal: c.goal, name: c.name, script: s.endsWith('\n') ? s : s + '\n'};
  });
  if (checks.length > 30) throw new Error('At most 30 goal checks.');
  const bare = gs.find(g => checks.length && !checks.some(c => c.goal === g.id));
  if (bare) throw new Error(`When the plan writes its own checks, every goal needs at least one: ${bare.id} has none.`);
  const oids = new Set();
  const objectives = (Array.isArray(m.objectives) ? m.objectives : []).map(o => {
    if (!o || !GID.test(String(o.id ?? '')) || oids.has(o.id)) throw new Error('Each objective needs its own short id (o1, o2, ...).');
    const t = clean(o.title, 200);
    if (t.length < 3 || t.length > 160) throw new Error(`Objective ${o.id} needs a title (3 to 160 characters).`);
    const gl = (Array.isArray(o.goals) ? o.goals : []).map(String).slice(0, 12);
    if (gl.some(x => !ids.has(x))) throw new Error(`Objective ${o.id} names a goal this plan does not have.`);
    oids.add(o.id);
    return {id: o.id, title: t, detail: clean(o.detail, 1000), goals: gl, depends: (Array.isArray(o.depends) ? o.depends : []).map(String).filter(x => oids.has(x) && x !== o.id).slice(0, 10)};
  });
  if (objectives.length > 40) throw new Error('At most 40 objectives.');
  const paths = (v, what) => {
    const l = Array.isArray(v) ? v : [];
    if (l.length > 20 || !l.every(p => typeof p === 'string' && PATHSPEC.test(p) && !p.includes('..') && !p.startsWith('/') && !p.startsWith('-'))) throw new Error(`${what}: up to 20 paths or patterns inside the repo.`);
    return l;
  };
  const li = m.limits && typeof m.limits === 'object' ? m.limits : {};
  const limits = Object.fromEntries(Object.entries(LIMITS).map(([k, b]) => [k, bounded(li[k], b, 'Limit ' + k)]));
  const quiet = String(li.quiet ?? '').trim();
  if (quiet && !QUIET.test(quiet)) throw new Error('Quiet hours are HH:MM-HH:MM, e.g. 09:00-17:30.');
  const tz = String(li.tz ?? 'America/New_York').trim();
  if (!TZNAME.test(tz)) throw new Error('The time zone must be a name such as America/New_York.');
  const ri = m.rigor && typeof m.rigor === 'object' ? m.rigor : {};
  const rigor = Object.fromEntries(Object.entries(RIGOR).map(([k, b]) => [k, bounded(ri[k], b, 'Rigor ' + k)]));
  for (const k of ['coverage', 'mutation']) rigor[k] = ri[k] === null || ri[k] === undefined || ri[k] === '' || ri[k] === false ? null : bounded(ri[k], [null, 0, 100], 'Rigor ' + k);
  rigor.adversarial = ri.adversarial !== false;
  rigor.reviewer = String(ri.reviewer ?? 'api').toLowerCase();
  if (!['api', 'box'].includes(rigor.reviewer)) throw new Error('The reviewer is api (the control droplet) or box.');
  rigor.lab = ri.lab === 'required' ? 'required' : 'off';                    // packet 09: only enrolled projects
  return {goals: gs, checks, objectives, paths: paths(m.paths, 'may change'), frozen: paths(m.frozen, 'never change'), limits: {...limits, quiet, tz}, rigor, ask: clean(m.ask, 2000)};
}

// build_prepare's counterpart for a master run: the builder must be a contract-3 worker (1.8.0 with master.py: the workbench).
export function validateMasterPlan(a, builders) {
  const args = a ?? {};
  const parsed = parseMasterMarkdown(args.master_markdown);
  const pick = k => (args[k] !== undefined && args[k] !== null && args[k] !== '' ? String(args[k]) : parsed[k]);
  const master = normalizeMaster(parsed.master);
  const repo = String(pick('repo') ?? '').trim();
  if (!REPO.test(repo)) throw new Error('repo must be "owner/name" on GitHub (front matter "repo:" in MASTER.md).');
  const list = builders ?? [];
  const able = list.filter(b => b.contract >= 3);
  if (!able.length) throw new Error('No builder can run master runs yet. They need the workbench box (worker 1.8.0 with master.py: install-procurator-builder-server.sh).');
  const want = String(pick('builder') ?? '').trim().toLowerCase();
  if (want && !NAME.test(want)) throw new Error('builder must be a builder name.');
  const pool = want ? able.filter(b => b.name === want) : able;
  if (!pool.length) throw new Error(`${want} cannot run master runs (it needs worker 1.8.0 with master.py). Builders that can: ${able.map(b => b.name).join(', ')}.`);
  const eligible = pool.filter(b => b.repos.includes(repo));
  if (!eligible.length) throw new Error(`${repo} is not on the allowed list of ${pool.map(b => b.label).join(' or ')}. Add it on the box: worker.py add-repo ${repo} --test "<test command>".`);
  const needs = needsSaid(args.needs != null && args.needs !== '' ? args.needs : parsed.needs), texts = checkTexts(master);
  const fit = fittest(needs ?? needsFound(texts), eligible);           // 0.3.12: of two workbenches, the one that has what the plan needs
  const b = fit.find(x => x.online) ?? fit[0];
  if (b.agents?.claude === false) throw new Error(`Claude Code is not installed on ${b.label}.`);
  const base = String(pick('base') || b.branches?.[repo] || 'main').trim();
  if (!BRANCH.test(base) || base.includes('..') || base.startsWith('-') || base.startsWith('/')) throw new Error('base must be a branch name.');
  const model = String(pick('model') ?? '').trim();
  if (model && !MODEL.test(model)) throw new Error('model must be a short model name (sonnet, opus, or a full model id).');
  const title = clean(pick('title'), 200).replace(/\s+/g, ' ');
  if (title.length < 3 || title.length > 100) throw new Error('The title ("# Title" in MASTER.md) must be 3-100 characters.');
  const requestId = String(args.request_id ?? '');
  if (!/^[A-Za-z0-9_-]{8,64}$/.test(requestId)) throw new Error('request_id must be 8-64 letters, digits, _ or - (reuse it when retrying the same plan).');
  const goal = clean(`Master run toward ${master.goals.length} goal(s): ` + master.goals.map(g => `${g.id}: ${g.text}`).join('; '), 4000);
  return {requestId, plan: {kind: 'master', repo, base, agent: 'claude', ...(model ? {model} : {}), builder: b.name, title, goal, acceptance: [],
    paths: master.paths.slice(0, 10), max_minutes: Math.min(60, master.limits.cycle_minutes), master}, mission: null, step: null,
    // 0.3.11: reference files, by library item id (the tool's list, or "references:" in the front matter); builds.mjs prepare() does the rest.
    references: referenceIds(args.references != null && args.references !== '' ? args.references : parsed.references), needs, texts};
}

export function masterReview(r, runsOn, advice = [], needs = []) {
  const p = r.plan, m = p.master, L = m.limits, R = m.rigor;
  const window = `${L.share}% of each ${L.window_h}-hour window of your plan`;
  return [`MASTER RUN REVIEW — ${r.id}`,
    `Repo: ${p.repo} (from ${p.base}${p.base_commit ? ' at ' + p.base_commit.slice(0, 12) : ', newest commit when it starts'}) · Claude Code on your plan${p.model ? ' (' + p.model + ')' : ''}`,
    'Runs on: ' + runsOn, ...needs, `Title: ${p.title}`, ...advice, '', 'Goals:', ...m.goals.map(g => `• ${g.id}: ${g.text}`), '',
    m.checks.length ? `Goal checks (yours, frozen from approval): ${m.checks.map(c => `${c.goal}-${c.name}`).join(', ')}` : 'Goal checks: none in the plan. The planner drafts them first and you approve them (/masterapprove) before any work starts.',
    m.objectives.length ? `Objectives: ${m.objectives.length} from the plan` : 'Objectives: the planner drafts the ledger.',
    `May change: ${m.paths.length ? m.paths.join(', ') : 'any file'} · Never: ${['.procurator/master/', ...m.frozen].join(', ')}`,
    `Pace: at most ${window}${L.quiet ? `, quiet ${L.quiet} (${L.tz})` : ''}; sleeps at your plan's limit until it resets.`,
    `Limits: ${L.max_cycles} cycles, ${L.max_days} days, ${L.attempts} attempts per objective, stops after ${L.stall} cycles without progress; ${L.cycle_minutes} min per cycle.`,
    `Done when: every goal check passes and ${R.passes} rigor pass(es) in a row find nothing: the suite ${R.reruns}× with no flaky test, a fresh clone, a whole-diff review by a different model` +
      (R.adversarial ? ', adversarial tests' : '') + (R.coverage !== null ? `, coverage ≥ ${R.coverage}%` : '') + (R.mutation !== null ? `, mutation score ≥ ${R.mutation}%` : '') +
      (R.lab === 'required' ? '. The plan asks for the lab, which is not available in this preview: this run hands off a draft that is NOT verified' : '') + '.', '',
    ...referenceLines(p.references),
    ...(m.paths.length ? ['If other files must change too, it asks you with the exact paths (SCOPE CHANGE) and leaves them alone until you approve.'] : []),
    'While it runs: one line per day; a parked objective asks you (/masteranswer); /masterpause, /masterresume, /buildnote steer it; /buildcancel stops it.',
    'What happens: each cycle is a fresh Claude Code session on branch procurator/' + r.id + '; a cycle that breaks a passing check or a test, edits a frozen path or weakens tests is thrown away. ' +
      'At the end: ONE draft pull request with the report. Nothing is merged or deployed.', '',
    'Approve within 30 minutes with the entire plain-text line:', `/buildapprove ${r.id} ${r.hash}`, `Cancel: /buildcancel ${r.id}`].join('\n');
}

// 0.3.12 (builder 1.8.8): what a run is doing now, in the same words as the box's own `master status` (master.py NOW).
const NOW = {start: 'getting the repository ready', plan: 'Claude Code is planning the run', redraft: 'Claude Code is rewriting the goal checks', agent: 'Claude Code is working on {o} (cycle {n})',
  tests: 'running the tests', checks: 'running the goal checks', rigor: 'final review, pass {n}', finish: 'writing the report and the pull request'};
const span = (ms, most) => { const n = Math.floor(ms / 60000); return (n > 0 ? `${n} min` : 'less than a minute') + (most ? ` of at most ${most}` : ''); };
const QUIET_MS = 5 * 60000;      // a builder reports every minute; after five without a word that is what to say
// status: the build's own status; seen: when the box last reported (ms).
export function nowLine(st, clock, {status = '', seen = 0, now = Date.now()} = {}) {
  if (['done', 'failed', 'cancelled', 'expired', 'rejected'].includes(status)) return '';
  if (seen && now - seen > QUIET_MS) return `Now: no word from the box for ${span(now - seen)}. It reports every minute while the builder runs.`;
  if (st?.sleep_until > now) return `Now: sleeping until ${clock(st.sleep_until)}: ${st.sleep_why}`;
  if (status === 'waiting_owner') return 'Now: waiting for your answer (its question is above in this chat)';
  const a = st?.doing;
  return a ? `Now: ${NOW[a.kind].replace('{o}', a.objective || 'the objective').replace('{n}', a.n || 1)}, ${span(now - a.since, a.minutes)}` : '';
}

// The box's MASTER-STATE summary line.
export function masterState(summary) {
  const s = String(summary ?? '');
  if (!s.startsWith('MASTER-STATE ')) return null;
  let v; try { v = JSON.parse(s.slice(13)); } catch { return null; }
  if (!v || typeof v !== 'object') return null;
  const n = x => typeof x === 'number' && Number.isFinite(x) ? x : 0;
  const objectives = (Array.isArray(v.o) ? v.o : []).slice(0, 40).filter(o => Array.isArray(o) && o.length === 4)
    .map(o => ({id: clean(o[0], 16), status: {o: 'open', d: 'done', p: 'parked'}[o[1]] ?? '?', attempts: n(o[2]), title: clean(o[3], 60)}));
  const gp = Array.isArray(v.gp) && v.gp.length === 2 ? v.gp : [0, 0], w = v.nw && typeof v.nw === 'object' ? v.nw : null;
  return {phase: clean(v.ph, 12), cycle: n(v.c), kept: n(v.k), discarded: n(v.x), clean_passes: n(v.cp), checks_passing: n(gp[0]), checks_total: n(gp[1]),
    sleep_until: n(v.sl) * 1000, sleep_why: clean(v.why, 80), agent_min: n(v.am), budget_min: n(v.ab), objectives, more: n(v.more),
    wait: ['answers', 'continue', 'extend', 'approve'].includes(v.wk) ? v.wk : '',      // 0.3.16 (builder 1.8.14): the word that ends the wait it is in
    ...(w && Object.hasOwn(NOW, w.k) ? {doing: {kind: w.k, since: n(w.s) * 1000, n: n(w.n), objective: GID.test(w.o ?? '') ? w.o : '', minutes: n(w.m)}} : {})};
}

export function statusText(r, st, clock, about = {}) {
  if (!st) return `Master run ${r.id} (${r.plan.title}): ${r.status.replace(/_/g, ' ')}. No state from the box yet.`;
  const phase = {setup: 'setting up', cycles: 'building', rigor: 'rigor pass', finish: 'finishing', done: 'done'}[st.phase] ?? st.phase, doing = nowLine(st, clock, {status: r.status, ...about});
  const by = goesOnBy(st, r.status, about.question);
  return [`Master run ${r.id} · ${r.plan.title} · ${r.plan.repo}`, ...(doing ? [doing] : []),
    `${phase} · cycle ${st.cycle} (${st.kept} kept, ${st.discarded} discarded) · goal checks ${st.checks_passing}/${st.checks_total} · clean rigor passes ${st.clean_passes}`,
    `Plan window: ${st.agent_min} of ${st.budget_min} min of agent time` + (st.sleep_until > Date.now() ? ` · sleeping until ${clock(st.sleep_until)}: ${st.sleep_why}` : ''),
    '', ...st.objectives.map(o => `${o.status === 'done' ? '✔' : o.status === 'parked' ? '⏸' : '•'} ${o.id} ${o.title}${o.attempts ? ` (${o.attempts} attempts)` : ''}`),
    ...(st.more ? [`… and ${st.more} more (ledger.json on the branch)`] : []), '',
    ...(about.questions?.length ? ['Waiting for your answer:', ...about.questions.slice(0, 4).flatMap(q => [`${q.oid}: ${q.question.length > 260 ? q.question.slice(0, 259).trimEnd() + '…' : q.question || q.title}`, ...answerLines(r.id, q)]), ''] : []),
    ...(by === 'continue' ? [`Let it go on: /mastercontinue ${r.id}`] : by === 'answers' ? ['It goes on by itself when you have answered.']
      : by === 'extend' ? [`Give it more room: /masterextend ${r.id} cycles 50`] : []),
    `Steer: /buildnote ${r.id} YOUR WORDS · Pause: /masterpause ${r.id} · Stop: /buildcancel ${r.id}`].join('\n');
}

// A note for the box fits the relay's 2,000 characters; a review that would not is shortened, never cut mid-JSON.
export function fitNote(req, answer) {
  let a = {...answer};
  let s = `ORCH ${req} ${JSON.stringify(a)}`;
  while (s.length > 2000 && Array.isArray(a.issues) && a.issues.length) { a = {...a, issues: a.issues.slice(0, -1)}; s = `ORCH ${req} ${JSON.stringify(a)}`; }
  for (const k of ['brief', 'summary', 'text']) if (s.length > 2000 && typeof a[k] === 'string') { a = {...a, [k]: a[k].slice(0, Math.max(0, a[k].length - (s.length - 2000) - 20))}; s = `ORCH ${req} ${JSON.stringify(a)}`; }
  if (s.length > 2000) s = `ORCH ${req} ${JSON.stringify({error: 'answer too long'})}`;
  return s;
}

function argsFor(kind, data, r, st, all) {
  const goals = r.plan.master.goals;
  const journal = all.filter(e => e.name === 'master:cycle').slice(-8).map(e => e.text);
  if (kind === 'pick') { let d = {}; try { d = JSON.parse(data); } catch {} return {kind, goals, objectives: st?.objectives ?? [], ready: Array.isArray(d.ready) ? d.ready.slice(0, 20) : [], journal}; }
  if (kind === 'review') return {kind, goals, diff: data};
  if (kind === 'judge') { let d = {}; try { d = JSON.parse(data); } catch {} return {kind, goals, tests: Array.isArray(d.tests) ? d.tests.slice(0, 12) : []}; }
  if (kind === 'lab') {                                                     // packet 09: only for a run its plan enrolled in the lab
    if (r.plan.master?.rigor?.lab !== 'required') throw new Error('this run is not enrolled in the lab');
    let d = {}; try { d = JSON.parse(data); } catch {}
    const sha = v => (/^[0-9a-f]{40}$/.test(v ?? '') ? v : null);
    return {kind, run: r.id, repo: r.plan.repo, candidate: sha(d.candidate), base: sha(d.base), round: Number(d.round) || 0,
            repaired: Array.isArray(d.repaired) ? d.repaired.filter(x => /^inc-[0-9a-f]{16}$/.test(x)).slice(0, 10) : []};
  }
  throw new Error('unknown request');
}

// Once per sweep (every 30 s) for each running master run: answer the box's orchestrator requests, tell the owner about parked
// objectives (once, then a reminder a day), and send the daily digest. Returns whether the job record changed.
export async function masterSweep(builds, r, rep, {send, now}) {
  let changed = false;
  const st = masterState(rep?.summary);
  const all = builds.progressAll(r.id);
  r.orchDone ??= [];
  for (const e of all) {
    if (e.name !== 'master:need') continue;
    let req; try { req = JSON.parse(e.text); } catch { continue; }
    if (!/^[a-f0-9]{8}$/.test(req?.r ?? '') || r.orchDone.includes(req.r) || !['pick', 'review', 'judge', 'lab'].includes(req.k)) continue;
    const parts = {}; let total = 0;
    for (const p of all) {
      if (p.name !== 'master:data' || !p.text.startsWith(req.r + ':')) continue;
      const m = /^[a-f0-9]{8}:(\d+)\/(\d+):([\s\S]*)$/.exec(p.text);
      if (m) { parts[Number(m[1])] = m[3]; total = Number(m[2]); }
    }
    const complete = Object.keys(parts).length === total;
    if (!complete && now() - (e.at || 0) < 2 * 60000) continue;      // the rest of the payload is still on its way
    r.orchDone = [...r.orchDone, req.r].slice(-60); changed = true;
    let answer;
    try {
      if (!complete) throw new Error('part of the request was lost on the way');
      if (!builds.orchestrate) throw new Error('no orchestrator on this box');
      answer = await builds.orchestrate(argsFor(req.k, Array.from({length: total}, (_, i) => parts[i + 1] ?? '').join(''), r, st, all));
      const {usage, seconds, ...rest} = answer ?? {};
      answer = rest;
      r.orchCalls = (r.orchCalls ?? 0) + 1;
    } catch (err) { answer = {error: clean(err?.message || err, 200)}; }
    builds.systemNote(r.id, fitNote(req.r, answer));
  }
  const title = r.plan.title;
  for (const e of all) {
    if (e.name !== 'master:park' || e.t !== 'question') continue;
    const key = 'park:' + digest(e.text);
    const oid = /^([a-z][a-z0-9-]{0,15}):/.exec(e.text)?.[1] ?? 'OBJECTIVE';
    if (!r.notified[key]) {
      const q = {oid, question: e.text.slice(oid.length + 1)};
      await send(key, [`MASTER RUN QUESTION — ${r.id} (${title})`, e.text, '', ...answerLines(r.id, q), 'The run goes on with the other objectives meanwhile.'].join('\n'), copyFor(r.id, q)); changed = true;
    }
  }
  // 0.3.12: a goal check that cannot run on the box, with no objective waiting on it alone.
  for (const e of all) {
    if (e.name !== 'master:needs' || e.t !== 'question') continue;
    const key = 'needs:' + digest(e.text);
    if (!r.notified[key]) { await send(key, `MASTER RUN QUESTION — ${r.id} (${title})\n${e.text}\nThe run goes on with the other work meanwhile.`); changed = true; }
  }
  // 0.3.12: the run asks to change files its plan does not allow. The paths are listed as they arrived, and the approval line appears only
  // when the code is over exactly this list.
  for (const q of scopeRequests(r.id, all)) {
    const key = 'scope:' + q.digest;
    if (r.notified[key] || (!q.whole && now() - q.at < 2 * 60000)) continue;
    const never = r.plan.master?.frozen ?? [];
    await send(key, q.whole
      ? [`SCOPE CHANGE — ${r.id} (${title})`, `Objective ${q.oid} asks to change files your plan does not allow:`, ...q.paths.map(p => '• ' + p + (p.includes('*') ? ' (every file that matches)' : p.endsWith('/') ? ' (the whole folder)' : '')), `Why, in the agent's words: ${q.why}`, '',
         'It leaves them alone until you decide, and the run goes on with the other objectives meanwhile.', ...(never.length ? [`Still never changed: ${never.join(', ')}`] : []), '',
         'Allow exactly these files with the entire plain-text line:', `/masterapprove ${r.id} ${q.digest}`, `Or say what to do instead: /masteranswer ${r.id} ${q.oid} YOUR ANSWER`].join('\n')
      : `MASTER RUN QUESTION — ${r.id} (${title})\n${q.oid}: it asks to change files outside your plan, but the list did not arrive whole, so it cannot be approved. Why: ${q.why}\n\nAnswer: /masteranswer ${r.id} ${q.oid} YOUR ANSWER\nThe run goes on with the other objectives meanwhile.`,
      q.whole ? `/masterapprove ${r.id} ${q.digest}` : null);      // 0.3.16: the approval line gets a button that copies it, whole
    changed = true;
  }
  const parked = (st?.objectives ?? []).filter(o => o.status === 'parked');
  if (parked.length && now() - (r.parkRemindedAt ?? r.approvedAt ?? now()) >= DAY) {
    r.parkRemindedAt = now(); changed = true;
    await send('park-reminder:' + Math.floor(now() / DAY), `Reminder: master run ${r.id} (${title}) has ${parked.length} parked objective(s): ${parked.map(o => o.id + ' ' + o.title).join('; ')}.\nThe questions, and the line that answers each: /masterstatus ${r.id}`);
  }
  if (st && now() - (r.masterDigestAt ?? r.approvedAt ?? now()) >= DAY) {
    const since = r.masterDigestAt ?? 0;
    r.masterDigestAt = now(); changed = true;
    let text = '';
    try {
      if (builds.orchestrate) text = (await builds.orchestrate({kind: 'digest', goals: r.plan.master.goals, state: st, journal: all.filter(e => e.name === 'master:cycle' && (e.at || 0) > since).map(e => e.text)}))?.text ?? '';
    } catch {}
    await send('digest:' + Math.floor(now() / DAY), `Master run ${r.id} · ${title} — the day:\n` + (text || statusText(r, st, t => new Date(t).toISOString().slice(11, 16))));
  }
  return changed;
}

const WORDS = {
  masterpause: ['Pause a master run (it finishes the current cycle first): /masterpause ID', () => 'CONTROL: pause', 'Pausing'],
  masterresume: ['Resume a paused master run: /masterresume ID', () => 'CONTROL: resume', 'Resuming'],
  mastercontinue: ['Let a stalled master run go on: /mastercontinue ID', () => 'CONTROL: continue', 'Continuing'],
};

export function registerMasterCommands(cmd, builds) {
  const run = (name, args) => runFor(name, args, builds.read().jobs);
  const master = id => {
    const r = builds.find(builds.read(), String(id ?? '').trim());
    if (r.plan?.kind !== 'master') throw new Error(`Build ${r.id} is not a master run.`);
    return r;
  };
  const state = r => masterState(builds.report(r.id)?.summary);
  cmd('masterstatus', 'A master run: phase, cycles, goal checks, objectives: /masterstatus ID', args => builds.masterStatus(run('masterstatus', args).r.id));
  for (const [name, [desc, text, verb]] of Object.entries(WORDS)) {
    if (name === 'mastercontinue') continue;
    cmd(name, desc, args => { const {r} = run(name, args); builds.control(r.id, text()); return `${verb} master run ${r.id}; the box reads it within a minute.`; });
  }
  // 0.3.13: what follows the id counts. An objective is the one to take next; any other words go to the agent first. Before, "ID o11" was
  // "no build with that id".
  cmd('mastercontinue', WORDS.mastercontinue[0], args => {
    const {r, rest} = run('mastercontinue', args), words = ownWords(rest), go = () => builds.control(r.id, 'CONTROL: continue');
    const o = state(r)?.objectives.find(x => x.id === words.toLowerCase().replace(/^(?:con|with)\s+/, ''));
    if (!words) {
      go();
      const qs = openQuestions(state(r), builds.progressAll(r.id));      // 0.3.16: said plainly when this is not what the run waits for
      if (qs.length && goesOnBy(state(r), r.status, builds.report(r.id)?.question) === 'answers')
        return [`That was sent, but master run ${r.id} is not waiting for it. It goes on when each of these has its answer:`,
          ...qs.slice(0, 4).flatMap(q => ['', `${q.oid}: ${q.question.length > 260 ? q.question.slice(0, 259).trimEnd() + '…' : q.question || q.title}`, ...answerLines(r.id, q)])].join('\n');
      return `Continuing master run ${r.id}; the box reads it within a minute.`;
    }
    if (o?.status === 'open') { builds.control(r.id, `CONTROL: next ${o.id}`); go(); return `Continuing master run ${r.id}, with ${o.id} next; the box reads it within a minute.`; }
    if (o) {
      go();
      return [`Continuing master run ${r.id}; the box reads it within a minute.`, ...(o.status === 'done' ? [`${o.id} is done already.`] : [`${o.id} waits for your answer:`, ...answerLines(r.id, openQuestions(state(r), builds.progressAll(r.id)).find(q => q.oid === o.id))])].join('\n');
    }
    builds.note(r.id, words); go();
    return `Continuing master run ${r.id}, with your words for the agent; the box reads them within a minute.`;
  });
  cmd('masterextend', 'Give a master run more cycles or days: /masterextend ID cycles 50 (or days 7)', args => {
    const {r, rest} = run('masterextend', args), m = /^(cycles|days)\s+(\d{1,4})$/.exec(rest);
    if (!m) return `Use: /masterextend ${r.id} cycles 50   or   /masterextend ${r.id} days 7`;
    builds.control(r.id, `CONTROL: extend ${m[1]} ${m[2]}`);
    return `Master run ${r.id}: ${m[2]} more ${m[1]}.`;
  });
  cmd('masteranswer', 'Answer a parked objective: /masteranswer ID OBJECTIVE your answer', args => {
    const {r, rest} = run('masteranswer', args), st = state(r), questions = openQuestions(st, builds.progressAll(r.id));
    const a = readAnswer(r, rest, st, questions);
    if (a.reply) return a.reply;
    builds.control(r.id, `ANSWER ${a.oid} ${clean(a.words, 1500)}`);
    const closes = saysDone(a.words) && builds.builders().some(b => b.name === r.builder && atLeast(b.version, '1.8.9'));
    return closes ? `${a.oid} accepted as done in master run ${r.id}; the run goes on with the next objective.` : `Answer for ${a.oid} sent to master run ${r.id}; it picks the objective up again.`;
  });
  cmd('masterapprove', 'Approve drafted goal checks or a scope change: /masterapprove ID DIGEST', args => {
    const m = /^([a-f0-9]{16})\s+([a-f0-9]{16})$/.exec(args);
    if (!m) return 'Send the entire line from the master run\'s message: /masterapprove ID DIGEST';
    master(m[1]);
    const s = scopeRequests(m[1], builds.progressAll(m[1])).find(q => q.digest === m[2]);   // 0.3.12
    if (s && !s.whole) throw new Error('The list of files for this scope change did not arrive whole, so it cannot be approved.');
    builds.control(m[1], `CONTROL: approve-checks ${m[2]}`);
    if (s) return `Scope change approved for master run ${m[1]}: it may now change ${s.paths.join(', ')} too.`;
    return `Goal checks ${m[2]} approved for master run ${m[1]}. If they changed since you read them, it asks again.`;
  });
  cmd('masterredraft', 'Ask for another draft of a master run\'s goal checks: /masterredraft ID what to change', args => {
    const {r, rest} = run('masterredraft', args), words = ownWords(rest);
    if (words.length < 5) return `Nothing was sent: say what is wrong with the checks, after the id: /masterredraft ${r.id} WHAT IS WRONG`;
    builds.control(r.id, `CONTROL: redraft ${clean(words, 1500)}`);
    return `Master run ${r.id}: the planner drafts the checks again with your note.`;
  });
}

export const MASTER_TOOL = {
  description: 'Prepare a MASTER RUN on the owner\'s workbench box from a MASTER.md (end goals with frozen goal checks, scope, rigor, limits): the box '
    + 'cycles on one branch with Claude Code on their plan until every goal check passes and the rigor passes are clean, then opens ONE draft PR. '
    + 'Sends them the exact review for /buildapprove. Use only when the owner asks for a master run (or gives a MASTER.md).',
  properties: {markdown: {type: 'string', description: 'The MASTER.md text (see config/MASTER.example.md in procurator-x). When a goal can only be shown in a real browser, put "needs: browser" in its front matter. Each objective names only the goals whose checks it makes pass itself; what closes the whole (an index of everything, a clean-up) is a goal of its own with one objective, the last.'},
    request_id: {type: 'string', description: 'Your own id for this request (8-64 chars); reuse it if you retry the same plan'},
    repo: {type: 'string', description: 'Optional: overrides MASTER.md front matter'}, base: {type: 'string'}, builder: {type: 'string'}, model: {type: 'string'}, title: {type: 'string'}},
  required: ['markdown', 'request_id'],
};
