import {ownerId} from './owner-config.mjs';
// Code builds on the owner's own machines (Nov 5 2026): their always-on Windows PC (WSL2) and their Mac. The assistant
// writes a build packet, the owner approves the exact packet with /buildapprove, a builder pulls it over its own restricted
// SSH key, runs Claude Code or Codex with their subscriptions on a fresh clone, runs the repo's own test command from
// that machine's config, and opens a DRAFT PR. The droplet never runs anything on their machines; nothing is merged or
// deployed. Files (state/procurator-build):
//   jobs.json, queue/<id>.json, cancel/<id>, notes/<id>/, refs/<id>/   this plugin (refs: a build's reference files, 0.3.11)
//   claims/, reports/, builders/<name>.json, progress/<id>.jsonl   build-relay.py (the name comes from the builder's SSH key)
// Live builds (0.31.0, Nov 8): a packet can be a BUILD.md (parsePacketMarkdown) and name the model; the builder streams
// progress, the owner steers with /buildnote ID text (queued in notes/, delivered once by the relay), a QUESTION from the
// agent puts the build in waiting_owner and reaches the owner at once; /buildlog ID shows the recent progress.
import fs from 'node:fs';
import {edition} from './connector-gate.mjs';
import path from 'node:path';
import crypto from 'node:crypto';
// PROCURATOR-X 0.2.0 (Dec 19 2026): master runs on the workbench box (master.mjs).
import {validateMasterPlan, masterReview, masterSweep, masterState, statusText, registerMasterCommands, checkTexts, scopeWords, MASTER_TOOL, INTERNAL} from './master.mjs';
// 0.3.8: GitHub reading, and the advice that goes with every build the assistant prepares (repos.mjs).
import {showTags, ownWords, runFor, openQuestions, copyFor, answerLines, goesOnBy} from './steer.mjs';   // 0.3.13
import {registerRepos, adviceFor, adviceLines, ADVICE, READ_FIRST, DONT_REPEAT, convo} from './repos.mjs';
// 0.3.11: files the owner sent in the chat go along with a build as reference files (references.mjs).
import {ReferenceStore, referenceIds, referenceLines, NEEDS_CORE} from './references.mjs';
// 0.3.12: what a plan needs from the machine, and what a builder says it has (needs.mjs).
import {featuresOf, needsSaid, needsFound, settleNeeds, needsLines, NEEDS} from './needs.mjs';
let NOTE_SEQ = 0;

export const OWNER = ownerId();
const OWNER_SESSION = 'agent:main:main';
const REPO = /^[A-Za-z0-9-]{1,39}\/[A-Za-z0-9._-]{1,100}$/;
const BRANCH = /^[A-Za-z0-9._/-]{1,100}$/;
const PATHSPEC = /^[A-Za-z0-9._/*-]{1,200}$/;
const PR = /^https:\/\/github\.com\/[A-Za-z0-9-]{1,39}\/[A-Za-z0-9._-]{1,100}\/pull\/\d{1,7}$/;
const ID = /^[a-f0-9]{16}$/;
const NAME = /^[a-z0-9-]{1,20}$/;
const MODEL = /^[A-Za-z0-9._:/-]{2,64}$/;
const REVIEWERS = ['auto', 'claude', 'codex', 'off'];
const PENDING_MS = 30 * 60000, ONLINE_MS = 3 * 60000, OFFLINE_ALERT_MS = 10 * 60000, QUEUE_MAX_MS = 24 * 3600000, HOLD_MS = 3600000;
const AGENTS = {claude: 'Claude Code', codex: 'Codex'};
const ACTIVE = ['queued', 'claimed', 'preparing', 'running', 'waiting_owner', 'testing', 'pushing', 'cancel_requested'];
const FINAL = ['done', 'failed', 'cancelled', 'expired', 'rejected'];
const WORKING = ['claimed', 'preparing', 'running', 'waiting_owner', 'testing', 'pushing'];
const PROGRESS_DIGEST_MS = 2 * 60000;
const REMIND_MS = 20 * 60000;   // 0.3.7: one reminder of a question nobody answered (a builder waits 60 minutes from 1.8.4)

const digest = v => crypto.createHash('sha256').update(JSON.stringify(v)).digest('hex').slice(0, 16);
function atomic(file, value) {
  const tmp = file + '.' + crypto.randomBytes(6).toString('hex') + '.tmp';
  fs.writeFileSync(tmp, JSON.stringify(value), {mode: 0o600});
  fs.renameSync(tmp, file);
}
const clean = (v, max) => String(v ?? '').replace(/[\u0000-\u0008\u000b-\u001f\u007f\u200b-\u200f\u2028\u2029\ufeff]/g, '').trim().slice(0, max);
// 0.44.0: long text is shortened at a sentence (or word) end with an ellipsis, never mid-word, and says so.
export function cut(v, n) {
  const s = String(v ?? '');
  if (s.length <= n) return s;
  const head = s.slice(0, n - 1), stop = Math.max(head.lastIndexOf('. '), head.lastIndexOf('.\n'), head.lastIndexOf('! '), head.lastIndexOf('? '), head.lastIndexOf('\n\n'));
  const at = stop > n * 0.5 ? stop + 1 : Math.max(head.lastIndexOf(' '), n * 0.8 | 0);
  return s.slice(0, at).trimEnd() + ' \u2026';
}
// 0.44.0: times in the owner's zone (progress lines were UTC).
export const TZ = process.env.PROCURATOR_TZ || 'America/New_York';
export const clock = t => new Intl.DateTimeFormat('en-US', {timeZone: TZ, hour: 'numeric', minute: '2-digit'}).format(new Date(t));
// 0.44.0: a worker question has a stable id; an answer names it, so an answer to an old question is refused.
export const questionId = q => crypto.createHash('sha256').update(String(q ?? '')).digest('hex').slice(0, 12);
const RID = /^[A-Za-z0-9_-]{8,64}$/;

// 0.43.0 (worker 1.6.0, honest results): the builder's per-test result, checked again here. Its state is one of five: passed,
// failed, not_run, unavailable (the command could not start) and stale, which only this side can tell: the pull request's head
// moved past the commit that was tested. A 1.5 report (status, command, output_tail) maps onto the same five.
const SHA = /^[0-9a-f]{40}$/;
const headsOf = h => {
  const out = {};
  if (!h || typeof h !== 'object' || Array.isArray(h)) return out;
  for (const [repo, br] of Object.entries(h).slice(0, 50)) {
    if (!REPO.test(repo) || !br || typeof br !== 'object') continue;
    out[repo] = Object.fromEntries(Object.entries(br).slice(0, 20).filter(([b, s]) => BRANCH.test(b) && SHA.test(s ?? '')));
  }
  return out;
};
const count =(v, hi = 1e7) => Number.isInteger(v) && v >= 0 && v <= hi ? v : 0;
const countsOf = c => c && typeof c === 'object' ? {total: count(c.total), passed: count(c.passed), failed: count(c.failed), skipped: count(c.skipped)} : null;
export function testsOf(t) {
  if (!t || typeof t !== 'object') return null;
  const legacy = {passed: 'passed', not_run: 'not_run', failed: 'failed', timed_out: 'failed'}[t.status] ?? 'not_run';
  const list = v => Array.isArray(v) ? v.slice(0, 20).filter(x => x && typeof x === 'object') : [];
  return {status: clean(t.status, 20), state: ['passed', 'failed', 'not_run', 'unavailable'].includes(t.state) ? t.state : legacy,
    command: clean(t.command, 200), output_tail: clean(t.output_tail, 2000), commit: SHA.test(t.commit ?? '') ? t.commit : null,
    structured: t.structured === true, counts: countsOf(t.counts), reruns: count(t.reruns, 5),
    failures: list(t.failures).map(f => ({name: clean(f.name, 160), message: clean(f.message, 160), since: ['new', 'base', 'unknown'].includes(f.since) ? f.since : 'unknown'})),
    failure_counts: {new: count(t.failure_counts?.new), base: count(t.failure_counts?.base), unknown: count(t.failure_counts?.unknown)},
    flaky: list(t.flaky).map(f => ({name: clean(f.name, 160), message: clean(f.message, 160)})), flaky_count: count(t.flaky_count),
    fixed_count: count(t.fixed_count), newly_skipped: Array.isArray(t.newly_skipped) ? t.newly_skipped.slice(0, 20).map(n => clean(n, 160)) : [],
    added: count(t.added), removed: count(t.removed), flaky_suite: t.flaky_suite === true, already_failing_suite: t.already_failing_suite === true,
    unexplained: t.unexplained === true, report_note: clean(t.report_note, 200),
    baseline: t.baseline && typeof t.baseline === 'object' ? {status: clean(t.baseline.status, 20), commit: SHA.test(t.baseline.commit ?? '') ? t.baseline.commit : null, counts: countsOf(t.baseline.counts)} : null};
}
export const testsState = (t, prHead) => !t ? 'not_run' : (t.state !== 'not_run' && t.commit && SHA.test(prHead ?? '') && prHead !== t.commit) ? 'stale' : t.state;
export function testsLine(t, prHead) {
  const st = testsState(t, prHead), cmd = t?.command ? ` (${t.command})` : '';
  if (st === 'not_run') return 'none configured for this repo';
  if (st === 'unavailable') return 'could not run' + cmd;
  if (st === 'stale') return `STALE — the pull request moved past the tested commit ${t.commit.slice(0, 7)}; these results are for older code`;
  const c = t.counts;
  if (st === 'passed') return 'passed' + (c ? ` (${c.passed} tests)` : '') + cmd;
  if (t.status === 'timed_out') return 'TIMED OUT' + cmd;
  const bits = [], fc = t.failure_counts;
  if (fc.new) bits.push(`${fc.new} new`);
  if (fc.unknown) bits.push(`${fc.unknown} failing`);
  if (fc.base) bits.push(`${fc.base} already failing before this change`);
  if (t.flaky_count) bits.push(`${t.flaky_count} flaky`);
  if (t.unexplained) bits.push('non-zero exit with no failing test in the report');
  if (!t.structured && t.flaky_suite) bits.push('flaky: passed when run again');
  else if (!t.structured && t.already_failing_suite) bits.push('already failing on the base commit');
  return 'FAILED' + (bits.length ? ' — ' + bits.join(', ') : ' (see the PR before merging)') + (c ? ` (${c.passed} of ${c.total} passed)` : '') + cmd;
}
const ago = ms => ms < 90000 ? 'just now' : ms < 3600000 ? Math.round(ms / 60000) + ' min ago' : ms < 172800000 ? Math.round(ms / 3600000) + ' h ago' : Math.round(ms / 86400000) + ' days ago';
const listOr = (xs, none) => xs.length ? xs.join(', ') : none;
const where = b => 'your ' + (b?.label || b?.name || 'builder');

// builders: [{name,label,online,repos,agents,default_agent,branches}] from builders/*.json
// A BUILD.md packet (0.31.0): optional front matter between --- lines (repo, base, agent, model, builder, paths, max_minutes),
// the first "# " heading as the title, "## Goal" as the goal, "## Acceptance" / "## Done when" bullets as checks, any other
// section appended to the goal. Explicit tool arguments win over the file.
export function parsePacketMarkdown(md) {
  const text = String(md ?? '').replace(/\r\n?/g, '\n');
  if (text.length > 20000) throw new Error('BUILD.md is longer than 20,000 characters.');
  const out = {};
  let body = text;
  const fm = /^---\n([\s\S]*?)\n---\n?/.exec(text);
  if (fm) {
    body = text.slice(fm[0].length);
    for (const line of fm[1].split('\n')) {
      const m = /^([A-Za-z_]+)\s*:\s*(.*)$/.exec(line.trim());
      if (!m) continue;
      const key = m[1].toLowerCase(), raw = m[2].replace(/\s+#.*$/, '').trim();
      const value = raw.replace(/^["']|["']$/g, '');
      if (key === 'references') out.references = referenceIds(value);
      else if (key === 'needs') out.needs = value;
      else if (key === 'paths' || key === 'acceptance') out[key] = value.replace(/^\[|\]$/g, '').split(',').map(x => x.trim().replace(/^["']|["']$/g, '')).filter(Boolean);
      else if (key === 'max_minutes') out.max_minutes = Number(value);
      else if (['repo', 'base', 'agent', 'model', 'review', 'review_model', 'builder', 'title', 'mission', 'step', 'request_id'].includes(key)) out[key] = value;
    }
  }
  const sections = {};
  let current = '_', title = null;
  for (const line of body.split('\n')) {
    const h1 = /^#\s+(.+)$/.exec(line), h2 = /^##\s+(.+)$/.exec(line);
    if (h1 && title === null) { title = h1[1].trim(); continue; }
    if (h2) { current = h2[1].trim().toLowerCase(); sections[current] ??= []; continue; }
    (sections[current] ??= []).push(line);
  }
  if (title && !out.title) out.title = title;
  const take = names => { for (const n of Object.keys(sections)) if (names.some(x => n.startsWith(x))) { const v = sections[n].join('\n').trim(); delete sections[n]; return v; } return ''; };
  const goal = take(['goal', 'what', 'task']);
  const done = take(['acceptance', 'done when', 'done', 'checks']);
  if (done) out.acceptance = [...(out.acceptance ?? []), ...done.split('\n').map(l => l.replace(/^\s*(?:[-*]|\d+[.)])\s*(?:\[[ xX]\]\s*)?/, '').trim()).filter(Boolean)];
  const rest = Object.entries(sections).filter(([k, v]) => v.join('').trim()).map(([k, v]) => (k === '_' ? '' : k.replace(/\b\w/g, c => c.toUpperCase()) + ':\n') + v.join('\n').trim()).join('\n\n');
  out.goal = [goal, rest].filter(Boolean).join('\n\n').trim();
  return out;
}

export function validatePlan(a, builders) {
  let args = a ?? {};
  if (args.markdown != null) {
    const {markdown, ...explicit} = args;
    const parsed = parsePacketMarkdown(markdown);
    args = {...parsed, ...Object.fromEntries(Object.entries(explicit).filter(([, v]) => v != null && v !== ''))};
  }
  const allowed = ['repo', 'base', 'agent', 'model', 'review', 'review_model', 'builder', 'title', 'goal', 'acceptance', 'paths', 'max_minutes', 'request_id', 'mission', 'step', 'references', 'needs'];
  const extra = Object.keys(args).filter(k => !allowed.includes(k));
  if (extra.length) throw new Error('Unknown field(s): ' + extra.join(', '));
  const repo = String(args.repo ?? '').trim();
  if (!REPO.test(repo)) throw new Error('repo must be "owner/name" on GitHub.');
  const list = builders ?? [];
  if (!list.length) throw new Error('No builder has checked in yet. The owner sets one up once: the workbench box installer (or the WSL installer on a Windows PC, or bin/setup-builder.sh on a Mac), then registers it on the server with the line it prints (sudo procurator machine add NAME KEY --builder).');
  const target = args.builder == null || args.builder === '' ? 'any' : String(args.builder).trim().toLowerCase();
  if (target !== 'any' && !NAME.test(target)) throw new Error('builder must be "any" or a builder name (' + list.map(b => b.name).join(', ') + ').');
  const pool = target === 'any' ? list : list.filter(b => b.name === target);
  if (!pool.length) throw new Error(`No builder named ${target}. Builders: ${list.map(b => `${b.name} (${b.label})`).join(', ')}.`);
  const eligible = pool.filter(b => b.repos.includes(repo));
  if (!eligible.length) throw new Error(`${repo} is not on the allowed list of ${target === 'any' ? 'any builder' : pool[0].label} (${pool.map(b => `${b.label}: ${listOr(b.repos, 'none yet')}`).join('; ')}). The owner adds it on that machine (Windows PC: in the Ubuntu window; Mac: in Terminal): python3 ~/Procurator/builder/worker.py add-repo ${repo}   (add --test "<command>" if the repo has tests)`);
  const preferred = eligible.find(b => b.online) ?? eligible[0];
  const base = args.base == null || args.base === '' ? (preferred.branches?.[repo] || 'main') : String(args.base).trim();
  if (!BRANCH.test(base) || base.includes('..') || base.startsWith('-') || base.startsWith('/')) throw new Error('base must be a branch name.');
  const agent = args.agent == null || args.agent === '' ? (preferred.default_agent || 'claude') : String(args.agent);
  if (!AGENTS[agent]) throw new Error('agent must be "claude" or "codex".');
  if (!eligible.some(b => b.agents?.[agent] !== false)) throw new Error(`${AGENTS[agent]} is not installed on ${eligible.map(b => b.label).join(' or ')}.`);
  const model = args.model == null || args.model === '' ? '' : String(args.model).trim();
  if (model && !MODEL.test(model)) throw new Error('model must be a short model name the agent accepts (e.g. opus, sonnet, gpt-5.3-codex).');
  const offered = eligible.flatMap(b => b.models?.[agent] ?? []);
  if (model && offered.length && !offered.includes(model)) throw new Error(`${model} is not on the builder's model list for ${AGENTS[agent]} (${[...new Set(offered)].join(', ')}). Leave model empty for the builder's default.`);
  const review = args.review == null || args.review === '' ? '' : String(args.review).trim().toLowerCase();
  if (review && !REVIEWERS.includes(review)) throw new Error('review must be auto (the other installed agent reviews the diff), claude, codex or off.');
  const reviewModel = args.review_model == null || args.review_model === '' ? '' : String(args.review_model).trim();
  if (reviewModel && !MODEL.test(reviewModel)) throw new Error('review_model must be a short model name.');
  const title = clean(args.title, 200).replace(/\s+/g, ' ');
  if (title.length < 3 || title.length > 100) throw new Error('title must be 3-100 characters.');
  const goal = clean(args.goal, 4001);
  if (goal.length < 10 || goal.length > 4000) throw new Error('goal must be 10-4000 characters: what to build or fix, precisely.');
  const acceptance = args.acceptance == null ? [] : args.acceptance;
  if (!Array.isArray(acceptance) || acceptance.length > 10) throw new Error('acceptance must be a list of up to 10 checks.');
  const checks = acceptance.map(x => clean(x, 301)).filter(Boolean);
  if (checks.some(x => x.length > 300)) throw new Error('each acceptance check must be under 300 characters.');
  const paths = args.paths == null ? [] : args.paths;
  if (!Array.isArray(paths) || paths.length > 10 || !paths.every(p => typeof p === 'string' && PATHSPEC.test(p) && !p.includes('..') && !p.startsWith('/') && !p.startsWith('-'))) throw new Error('paths must be up to 10 repo-relative folders or file patterns (e.g. "src/", "docs/*.md").');
  const max = args.max_minutes == null ? 30 : Number(args.max_minutes);
  if (!Number.isInteger(max) || max < 5 || max > 60) throw new Error('max_minutes must be 5-60.');
  const requestId = String(args.request_id ?? '');
  if (!/^[A-Za-z0-9_-]{8,64}$/.test(requestId)) throw new Error('request_id must be 8-64 letters, digits, _ or - (reuse it when retrying the same build).');
  // Optional link to a task packet step (Nov 6): the dashboard shows it and the finished build is written back as evidence.
  const mission = args.mission == null || args.mission === '' ? null : String(args.mission).toLowerCase();
  if (mission !== null && !/^[a-z0-9-]{2,24}$/.test(mission)) throw new Error('mission must be a packet name from mission_list.');
  const step = args.step == null || args.step === '' ? null : String(args.step);
  if (step !== null && !/^[A-Za-z0-9._:-]{1,48}\/s\d{1,2}$/.test(step)) throw new Error('step must look like THREAD/s2.');
  // 0.3.11: reference files, as library item ids here; prepare() turns them into the names, sizes and fingerprints the approval covers.
  const references = referenceIds(args.references);
  return {requestId, plan: {repo, base, agent, ...(model ? {model} : {}), ...(review ? {review} : {}), ...(reviewModel ? {review_model: reviewModel} : {}), builder: target, title, goal, acceptance: checks, paths, max_minutes: max}, mission, step, references, needs: needsSaid(args.needs), texts: checks};
}

// Why a build does not count as verified; empty = verified. The Verification line and, since 0.3.6, the message's first words use it.
function verificationGaps(v, tests, prHead) {
  // 0.43.0: "verified" needs the tests to have passed at the PR's current head, whatever an older builder said.
  const st = testsState(tests, prHead), gaps = [...(v.gaps || [])];
  if (st === 'stale') gaps.unshift('The pull request moved past the tested commit.');
  else if (v.passed && st !== 'passed') gaps.unshift(st === 'not_run' ? 'Nothing was tested.' : 'The tests did not pass.');
  // X-LAB packet 01: a review that asked for changes never reads as verified, whatever an older builder said (the dashboard's rule too).
  if (v.review?.verdict === 'request_changes' && !gaps.some(g => /review/i.test(g))) gaps.push('The review asked for changes.');
  return gaps;
}
export class Builds {
  constructor(dir, gateway, now = () => Date.now()) {
    this.dir = dir; this.gateway = gateway; this.now = now;
    fs.mkdirSync(dir, {recursive: true, mode: 0o700});
    for (const d of ['queue', 'cancel', 'claims', 'reports', 'builders', 'notes', 'progress', 'packets']) fs.mkdirSync(path.join(dir, d), {recursive: true, mode: 0o700});
    this.file = path.join(dir, 'jobs.json');
    this.refs = new ReferenceStore(dir);
  }
  read() { try { return JSON.parse(fs.readFileSync(this.file, 'utf8')); } catch (e) { if (e.code === 'ENOENT') return {jobs: []}; throw e; } }
  save(j) { j.jobs = j.jobs.slice(-200); atomic(this.file, j); }
  find(j, id) { const r = j.jobs.find(x => x.id === String(id ?? '').trim()); if (!r) throw new Error('No build with that id.'); return r; }
  builders() {
    let names = [];
    try { names = fs.readdirSync(path.join(this.dir, 'builders')).filter(f => f.endsWith('.json')).map(f => f.slice(0, -5)).filter(n => NAME.test(n)); } catch {}
    const out = [];
    for (const name of names.sort()) {
      let b; try { b = JSON.parse(fs.readFileSync(path.join(this.dir, 'builders', name + '.json'), 'utf8')); } catch { continue; }
      if (!b || typeof b !== 'object') continue;
      const seen = Number(b.seen_at) || 0;
      out.push({name, label: clean(b.label, 30) || name, online: this.now() - seen < ONLINE_MS, seen_at: seen, last_seen: seen ? ago(this.now() - seen) : 'never',
        repos: Array.isArray(b.repos) ? b.repos.filter(r => typeof r === 'string' && REPO.test(r)) : [],
        agents: {claude: b.agents?.claude === true, codex: b.agents?.codex === true}, default_agent: AGENTS[b.default_agent] ? b.default_agent : null,
        models: Object.fromEntries(Object.keys(AGENTS).map(k => [k, Array.isArray(b.models?.[k]) ? b.models[k].filter(m => typeof m === 'string' && MODEL.test(m)).slice(0, 20) : []])),
        default_models: Object.fromEntries(Object.keys(AGENTS).map(k => [k, typeof b.defaults?.models?.[k] === 'string' && MODEL.test(b.defaults.models[k]) ? b.defaults.models[k] : null])),
        live: b.live !== false,
        branches: b.branches && typeof b.branches === 'object' ? b.branches : {}, busy: ID.test(b.busy ?? '') ? b.busy : null, host: clean(b.host, 60),
        // 0.44.0 (worker 1.7.0): contract 2 = checks out the exact reviewed commit; heads = the commit each allowed branch points at.
        contract: Number.isInteger(b.contract) ? b.contract : 1, heads: headsOf(b.heads), heads_at: Number(b.heads_at) || 0,
        // 0.3.11 (worker 1.8.6): this builder fetches a build's reference files
        references: b.references === true, version: clean(b.version, 40),
        // 0.3.12 (worker 1.8.7, PROCURATOR 0.59.8): what this builder can do, {name: short text}; null = it did not say
        features: featuresOf(b.features)});
    }
    return out;
  }
  eligible(plan) { return this.builders().filter(b => (plan.builder === 'any' || !plan.builder || b.name === plan.builder) && b.repos.includes(plan.repo)); }
  report(id) {
    let r; try { r = JSON.parse(fs.readFileSync(path.join(this.dir, 'reports', id + '.json'), 'utf8')); } catch { return null; }
    if (!r || typeof r !== 'object') return null;
    return {status: String(r.status ?? ''), builder: NAME.test(r.builder ?? '') ? r.builder : null, message: clean(r.message, 600), summary: clean(r.summary, 3000), pr_url: PR.test(r.pr_url ?? '') ? r.pr_url : null,
      branch: /^procurator\/[a-f0-9]{16}$/.test(r.branch ?? '') ? r.branch : null,
      tests: testsOf(r.tests), pr_head: SHA.test(r.pr_head ?? '') ? r.pr_head : null, base_commit: SHA.test(r.base_commit ?? '') ? r.base_commit : null,
      files: Array.isArray(r.files) ? r.files.slice(0, 60).map(f => clean(f, 200)) : [], file_count: Number.isInteger(r.file_count) ? r.file_count : undefined,
      insertions: Number.isInteger(r.insertions) ? r.insertions : undefined, deletions: Number.isInteger(r.deletions) ? r.deletions : undefined,
      duration_s: Number.isInteger(r.duration_s) ? r.duration_s : undefined, cost_usd: typeof r.cost_usd === 'number' ? r.cost_usd : undefined,
      question: clean(r.question, 1500) || null, model: MODEL.test(r.model ?? '') ? r.model : null, progress_count: Number.isInteger(r.progress_count) ? r.progress_count : 0,
      verification: this.verificationOf(r.verification), pr_state: ['OPEN', 'MERGED', 'CLOSED'].includes(r.pr_state) ? r.pr_state : null, merged_at: typeof r.merged_at === 'string' ? clean(r.merged_at, 40) : null,
      updated_at: Number(r.updated_at) || 0};
  }
  verificationOf(v) {
    if (!v || typeof v !== 'object') return null;
    const checks = (Array.isArray(v.checks) ? v.checks : []).slice(0, 10).map(c => ({n: Number(c.n) || 0, text: clean(c.text, 300), status: clean(c.status, 12), output: clean(c.output, 600)}));
    const rv = v.review && typeof v.review === 'object' ? {verdict: clean(v.review.verdict, 20), agent: AGENTS[v.review.agent] ? v.review.agent : '', model: MODEL.test(v.review.model ?? '') ? v.review.model : '',
      summary: clean(v.review.summary, 1500), issues: (Array.isArray(v.review.issues) ? v.review.issues : []).slice(0, 12).map(i => ({severity: clean(i.severity, 8), file: clean(i.file, 200), text: clean(i.text, 500)}))} : null;
    return {checks, review: rv, rounds: Number(v.rounds) || 0, unresolved: clean(v.unresolved, 20) || null, screenshots: Number(v.screenshots) || 0, screenshot_note: clean(v.screenshot_note, 300), passed: v.passed === true,
      gaps: (Array.isArray(v.gaps) ? v.gaps : []).slice(0, 10).map(g => clean(g, 200)).filter(Boolean)};
  }
  verificationLines(v, agent, tests, prHead) {
    if (!v) return [];
    const out = [];
    if (v.checks.length) {
      const ok = v.checks.filter(c => c.status === 'passed').length;
      out.push(`Acceptance: ${ok}/${v.checks.length} checks passed` + (ok < v.checks.length ? ' — ' + v.checks.filter(c => c.status !== 'passed').map(c => `#${c.n} ${c.status.replace(/_/g, ' ')}`).join(', ') : ''));
    }
    if (v.review) out.push(`Review (${AGENTS[v.review.agent] || 'reviewer'}${v.review.model ? ', ' + v.review.model : ''}): ${v.review.verdict.replace(/_/g, ' ')}` + (v.review.summary ? ' — ' + cut(v.review.summary, 700) : ''));
    if (v.screenshots) out.push(`Screenshots: ${v.screenshots} in the PR`);
    else if (v.screenshot_note) out.push('Screenshots: none (' + v.screenshot_note + ')');
    if (v.rounds) out.push(`${v.rounds} fix round(s) were sent back to ${AGENTS[agent] || 'the agent'}`);
    const gaps = verificationGaps(v, tests, prHead);
    if (v.passed && !gaps.length) out.push('Verification: verified — the tests passed at this commit' + (v.checks.length ? ', every acceptance check passed' : '') + (v.review ? ' and the review approved' : ''));
    else out.push('Verification: NOT VERIFIED — ' + (gaps.length ? gaps.join(' ') : (v.unresolved ? `open items (${v.unresolved.toLowerCase()}). ` : '') + "Read the PR's Verification section before merging."));
    return out;
  }
  // progress/<id>.jsonl (relay-written): the last n entries, each {t, text, name?, at}.
  progress(id, n = 15) {
    return this.progressAll(id).filter(e => !INTERNAL(e)).slice(-n);   // 0.2.0: a master run's orchestrator traffic is not shown
  }
  progressAll(id) {
    if (!ID.test(id ?? '')) return [];
    let lines; try { lines = fs.readFileSync(path.join(this.dir, 'progress', id + '.jsonl'), 'utf8').split('\n').filter(Boolean); } catch { return []; }
    return lines.map(l => { try { const e = JSON.parse(l); return {t: clean(e.t, 10), text: String(e.text ?? '').replace(/[\u0000-\u0008\u000b-\u001f\u007f]/g, '').slice(0, 400), name: clean(e.name, 40) || null, at: Number(e.at) || 0}; } catch { return null; } }).filter(Boolean);
  }
  // 0.3.7: what the agent asked and what the owner wrote, from the log, also when the build is long over: [{asked, answered}]. asked is
  // null for a note that answers nothing; answered is null when the wait ended without an answer. Without it the assistant told the
  // owner that a build had never asked him and that his own answer was the builder's invention.
  ownerSaid(id) {
    const out = []; let open = null;
    for (const e of this.progress(id, 5000)) {
      if (e.t === 'question') { open = {asked: e.text, answered: null}; out.push(open); }
      else if (e.t === 'note') { if (open && open.answered === null) open.answered = e.text; else out.push({asked: null, answered: e.text}); open = null; }
    }
    return out.slice(-10);
  }
  // 0.2.0: <ms>-<seq><rand>.json (the relay's pattern). The sequence keeps two notes written in the same millisecond in
  // the order they were written (a pause then a resume, two orchestrator answers); the relay delivers them sorted by name.
  noteFile() {
    NOTE_SEQ = (NOTE_SEQ + 1) % 0x10000;
    return `${String(this.now()).padStart(13, '0')}-${NOTE_SEQ.toString(16).padStart(4, '0')}${crypto.randomBytes(2).toString('hex')}.json`;
  }
  // 0.2.0: a note from PROCURATOR itself (the orchestrator's answer, a master run control), not counted as the owner's note.
  systemNote(id, text) {
    if (!ID.test(id ?? '')) throw new Error('No build with that id.');
    const d = path.join(this.dir, 'notes', id);
    fs.mkdirSync(d, {recursive: true, mode: 0o700});
    atomic(path.join(d, this.noteFile()), {text: String(text).slice(0, 2000), at: this.now()});
  }
  control(id, text) {
    const r = this.find(this.read(), id);
    if (r.plan?.kind !== 'master') throw new Error(`Build ${r.id} is not a master run.`);
    if (!ACTIVE.includes(r.status) || r.status === 'queued') throw new Error(`Master run ${r.id} is ${r.status.replace(/_/g, ' ')}; it reads instructions only while the box runs it.`);
    this.systemNote(r.id, text);
    return {id: r.id, queued: true};
  }
  masterStatus(id) {
    const r = this.find(this.read(), id), rep = this.report(r.id);
    const st = masterState(rep?.summary);
    return statusText(r, st, clock, {seen: rep?.updated_at ?? 0, now: this.now(), question: rep?.question, questions: ACTIVE.includes(r.status) ? openQuestions(st, this.progressAll(r.id)) : []});
  }
  progressLine(e) {
    const t = e.at ? clock(e.at) + ' ' : '';
    if (e.t === 'tool') return `${t}▸ ${e.name || 'tool'}${e.text ? ' ' + e.text : ''}`;
    if (e.t === 'say') return `${t}${e.text}`;
    if (e.name === 'master:scope') return `${t}❓ ${scopeWords(e.text)}`;   // 0.3.12
    if (e.t === 'question') return `${t}❓ ${e.text}`;
    if (e.t === 'note') return `${t}You: ${e.text}`;
    if (e.t === 'result') return `${t}✔ ${e.text}`;
    return `${t}${e.text}`;
  }
  // /buildfrom SLUG: the BUILD.md the Packet Composer saved for a coding packet (packets/<slug>.md, written by the web broker).
  async fromPacket(slug, assertOwner = () => {}) {
    assertOwner();
    const name = String(slug ?? '').trim().toLowerCase();
    if (!/^[a-z0-9][a-z0-9-]{1,23}$/.test(name)) throw new Error('Use: /buildfrom SLUG — the packet name the Composer gave you (letters, digits, hyphens).');
    let md; try { md = fs.readFileSync(path.join(this.dir, 'packets', name + '.md'), 'utf8'); } catch { throw new Error(`No BUILD.md saved for "${name}". Save the coding packet in the Composer first (dashboard › Compose), or paste the BUILD.md here.`); }
    const out = await this.prepare({markdown: md, mission: name, request_id: 'buildfrom-' + name + '-' + digest(md).slice(0, 8)});
    return {...out, packet: name};
  }
  // /buildnote: the owner's message for the agent, queued for the relay to hand over with the builder's next report.
  note(id, text, assertOwner = () => {}) {
    assertOwner();
    const j = this.read(), r = this.find(j, id);
    const msg = clean(text, 2000);
    if (msg.length < 2) throw new Error('Write the message after the id: /buildnote ID what you want the agent to do or know.');
    if (!ACTIVE.includes(r.status) || r.status === 'queued') throw new Error(`Build ${r.id} is ${r.status.replace(/_/g, ' ')}; notes reach the agent only while it is working.`);
    const d = path.join(this.dir, 'notes', r.id);
    fs.mkdirSync(d, {recursive: true, mode: 0o700});
    const name = this.noteFile();
    atomic(path.join(d, name), {text: msg, at: this.now()});
    r.notes = (r.notes ?? 0) + 1; this.save(j);
    return {id: r.id, status: r.status, queued: true, answers_question: r.status === 'waiting_owner'};
  }
  labelOf(name) { return this.builders().find(b => b.name === name)?.label || name || 'builder'; }

  async route() {
    try {
      const s = (await this.gateway('sessions.describe', {key: OWNER_SESSION}))?.session;
      const route = s?.deliveryContext;
      if ((route?.channel ?? s?.lastChannel) === 'telegram' && String(route?.to ?? s?.lastTo ?? '').replace(/^telegram:/, '') === OWNER) return route?.accountId ? {accountId: route.accountId} : {};
    } catch {}
    return {};
  }
  async notify(message, key) {
    await this.gateway('send', {channel: 'telegram', to: OWNER, ...(await this.route()), message: showTags(message), idempotencyKey: 'procurator-build:' + key});
  }
  // 0.3.13: a question with one line the owner can send as it stands: through the broker, which puts a copy button under it (PROCURATOR
  // 0.59.8; an older one sends it without). Plain send when it is unreachable.
  async ask(message, key, copy = null) {
    if (copy && message.includes(copy) && message.length <= 4096 && this.ownerMessage && await this.ownerMessage(message, copy).catch(() => false)) return;
    await this.notify(message, key);
  }

  // 0.44.0: the commit the build starts from, fixed at review time. A contract-2 builder (worker 1.7.0) reports the commit each
  // allowed branch points at; the freshest report wins. It is part of the plan, so of the approval code: a later push to the
  // branch cannot change what was approved. No report → no pin (Telegram can still approve; the dashboard cannot).
  pin(plan) {
    const heads = this.eligible(plan).filter(b => b.contract >= 2 && b.heads[plan.repo]?.[plan.base]).sort((a, b) => b.heads_at - a.heads_at);
    return heads.length ? heads[0].heads[plan.repo][plan.base] : null;
  }
  // 0.3.8: advise = the build comes from the assistant's own tool: it must have read the repository, and its advice goes in the review.
  // Advice is kept beside the plan, not in it: the approval code covers what the builder does.
  async prepare(args, {deliver = 'telegram', advise = false, by = ''} = {}) {
    let said; if (advise) { const {advice, ...rest} = args ?? {}; said = advice; args = rest; }
    const {requestId, plan, mission, step, references, needs, texts} = args?.master_markdown != null ? validateMasterPlan(args, this.builders()) : validatePlan(args, this.builders());
    const commit = this.pin(plan);
    if (commit) plan.base_commit = commit;
    // 0.3.12: a plan that needs something its builder does not have is not prepared; the message says what to do about it.
    const need = settleNeeds(needs, needsFound(texts), this.eligible(plan));
    if (need) plan.needs = need;
    // 0.3.11: the reference files become part of the plan (name, size, sha256), so the approval code covers exactly those bytes.
    let files = [];
    if (references?.length) {
      if (!this.askReferences) throw new Error('Reference files are not available on this server.');
      const el = this.eligible(plan);
      if (!el.some(b => b.references)) {
        // A server older than 0.59.8 does not keep what a builder says about reference files: then the server is what to update.
        const newEnough = b => { const m = /^(\d+)\.(\d+)\.(\d+)/.exec(b.version ?? ''); return !!m && (Number(m[1]) * 1e6 + Number(m[2]) * 1e3 + Number(m[3])) >= 1008006; };
        if (el.some(newEnough)) throw new Error(NEEDS_CORE);
        throw new Error(`Reference files need builder 1.8.6 or later, and ${listOr(el.map(b => b.label), 'the builder')} ${el.length > 1 ? 'are' : 'is'} older. The owner updates the builder (the manual: /manual xsetup), or the build is prepared without reference files.`);
      }
      files = await this.refs.collect(references, this.askReferences);
      plan.references = files.map(({id, name, bytes, sha256}) => ({id, name, bytes, sha256}));
    }
    const hash = digest(plan);
    let advice = null;
    if (advise && this.looked) advice = adviceFor(plan.repo, said, await this.looked(plan.repo, by).catch(() => null));
    const j = this.read();
    const same = j.jobs.find(x => x.requestId === requestId);
    if (same) {
      if (same.hash !== hash) throw new Error('That request_id was already used for a different build; use a new request_id for a revision.');
      if (same.status === 'pending' && same.expiresAt > this.now()) {
        if (advice) { same.advice = advice; this.save(j); }
        if (deliver === 'telegram') await this.sendReview(same.id);
        return {id: same.id, status: 'awaiting_approval', review_sent: deliver === 'telegram', note: 'Same packet; review re-sent.'};
      }
      return {id: same.id, status: same.status};
    }
    if (j.jobs.filter(x => ACTIVE.includes(x.status) || (x.status === 'pending' && x.expiresAt > this.now())).length >= 5) throw new Error('Five builds are already pending or running; finish or cancel one first.');
    const r = {id: crypto.randomBytes(8).toString('hex'), requestId, plan, hash, status: 'pending', createdAt: this.now(), expiresAt: this.now() + PENDING_MS, notified: {}, ...(advice ? {advice} : {}), ...(mission ? {mission, step} : {})};
    if (files.length) this.refs.put(r.id, files);
    j.jobs.push(r); this.save(j);
    if (deliver === 'telegram') await this.sendReview(r.id);
    const online = this.eligible(plan).filter(b => b.online);
    return {id: r.id, status: 'awaiting_approval', review_sent: deliver === 'telegram', runs_on: online.length ? online.map(b => b.label).join(' or ') + ' (online)' : 'no eligible builder is online; it waits until one is'};
  }
  runsOn(plan) {
    const el = this.eligible(plan);
    const desc = el.map(b => `${b.label} (${b.online ? 'online' : 'offline, last seen ' + b.last_seen})`);
    if (plan.builder && plan.builder !== 'any') return desc[0] ?? plan.builder;
    return el.length === 1 ? desc[0] : 'the first free of: ' + desc.join(', ');
  }
  review(r) {
    const p = r.plan;
    if (p.kind === 'master') return masterReview(r, this.runsOn(p), adviceLines(r.advice), needsLines(p, checkTexts(p.master), this.eligible(p)));
    return [`BUILD REVIEW — ${r.id}`,
      `Repo: ${p.repo} (from ${p.base}${p.base_commit ? ' at ' + p.base_commit.slice(0, 12) : ', newest commit when it starts'}) · ${AGENTS[p.agent]}${p.model ? ' (' + p.model + ')' : ''}` + (p.review === 'off' ? ' · no independent review' : ` · reviewed by ${p.review && p.review !== 'auto' ? AGENTS[p.review] : 'the other agent'}${p.review_model ? ' (' + p.review_model + ')' : ''}`),
      'Runs on: ' + this.runsOn(p), ...needsLines(p, p.acceptance, this.eligible(p)),
      `Title: ${p.title}`, ...adviceLines(r.advice), '', 'Goal:', p.goal,
      ...(p.acceptance.length ? ['', 'Done when:', ...p.acceptance.map(x => '• ' + x)] : []), '',
      ...referenceLines(p.references),
      'Files it may change: ' + (p.paths.length ? p.paths.join(', ') : 'any file in the repo'),
      `Time limit: ${p.max_minutes} min`, '',
      'While it works: I message you its progress; /buildnote ' + r.id + ' YOUR WORDS steers it, and if it needs a decision it stops and asks you.',
      'Before the PR opens: its acceptance checks run, the tests run, and ' + (p.review === 'off' ? 'no second agent reviews it (review: off).' : 'a second agent reviews the diff; failures go back to it first.'), '',
      `What happens: the builder clones the repo into a fresh folder, runs ${AGENTS[p.agent]} with your own subscription on branch procurator/${r.id}, runs the test command saved in that machine's builder settings, and opens a DRAFT pull request for you to review. Nothing is merged or deployed, and secrets are blocked from the change.`, '',
      'Approve within 30 minutes with the entire plain-text line:', `/buildapprove ${r.id} ${r.hash}`, `Cancel: /buildcancel ${r.id}`].join('\n');
  }
  async sendReview(id) {
    const r = this.find(this.read(), id);
    if (r.status !== 'pending' || r.expiresAt <= this.now()) throw new Error('That build review is no longer pending; prepare it again.');
    // 0.34.1: through the broker so the /buildapprove and /buildcancel lines get copy buttons; plain send if it is unreachable.
    const text = this.review(r);
    if (!(this.ownerMessage && await this.ownerMessage(text).catch(() => false))) await this.notify(text, `review:${r.id}:${r.hash}`);
    return {id: r.id, status: 'awaiting_approval', review_sent: true};
  }
  approve(id, hash, assertOwner = () => {}, expect = null) {
    assertOwner();
    const j = this.read(), r = this.find(j, id);
    // 0.44.0 (dashboard): the owner approved exactly this starting commit; a build without a pinned commit cannot be approved there.
    if (expect && (!r.plan.base_commit || expect.base_commit !== r.plan.base_commit)) throw Object.assign(new Error(r.plan.base_commit ? 'The starting commit changed since you reviewed this build. Review it again.' : 'No builder reported the starting commit for this build, so it cannot be approved from the dashboard. Update the builder (worker 1.7.0) or approve in Telegram.'), {conflict: true});
    if (r.status !== 'pending') throw new Error(`Build ${r.id} is ${r.status.replace(/_/g, ' ')}; nothing to approve.`);
    if (r.expiresAt <= this.now()) { r.status = 'expired'; this.save(j); throw new Error('That build review expired; ask the assistant to prepare it again.'); }
    if (String(hash ?? '').trim() !== r.hash || digest(r.plan) !== r.hash) throw new Error('The approval code does not match this build packet. Nothing was queued.');
    // 0.3.11: the files the plan names must still be on the server, byte for byte, when the build is queued.
    if (r.plan.references?.length && !this.refs.check(r.id, r.plan.references)) throw new Error('The reference files of this build are no longer on the server as they were reviewed. Nothing was queued; ask the assistant to prepare it again.');
    const q = path.join(this.dir, 'queue', r.id + '.json');
    if (!fs.existsSync(q)) atomic(q, {id: r.id, approved_at: this.now(), plan: r.plan, hash: r.hash, version: r.plan.base_commit ? 2 : 1, ...(r.plan.base_commit ? {base_commit: r.plan.base_commit} : {})});
    r.status = 'queued'; r.approvedAt = this.now(); r.approvedVia = expect ? 'dashboard' : 'telegram'; this.save(j);
    const online = this.eligible(r.plan).filter(b => b.online);
    return {id: r.id, status: 'queued', online: online.map(b => b.label)};
  }
  cancel(id) {
    const j = this.read(), r = this.find(j, id);
    if (FINAL.includes(r.status)) return {id: r.id, status: r.status};
    if (r.status === 'pending') r.status = 'cancelled';
    else { fs.writeFileSync(path.join(this.dir, 'cancel', r.id), String(this.now()), {mode: 0o600}); r.status = fs.existsSync(path.join(this.dir, 'claims', r.id + '.json')) ? 'cancel_requested' : 'cancelled'; }
    this.save(j);
    return {id: r.id, status: r.status};
  }
  view(r) {
    const rep = this.report(r.id);
    const status = r.status === 'pending' && r.expiresAt <= this.now() ? 'expired' : r.status;
    // 0.3.12: the assistant read "pending" as "approved and waiting its turn" and said the approval had gone through (Dec 24).
    return {id: r.id, status, ...(status === 'pending' ? {approval: 'NOT approved. Nothing runs until the owner sends the /buildapprove line of its review themselves; never say it went through while the status is pending.'} : {}), kind: r.plan.kind === 'master' ? 'master' : 'build', ...(r.plan.kind === 'master' && rep ? {master: masterState(rep.summary) ?? undefined} : {}),
      repo: r.plan.repo, base: r.plan.base, agent: r.plan.agent, model: r.plan.model || undefined, title: r.plan.title, target: r.plan.builder || 'any', base_commit: r.plan.base_commit || undefined,
      ...(r.plan.references?.length ? {reference_files: r.plan.references.map(x => x.name)} : {}), created: new Date(r.createdAt).toISOString(), ...(r.mission ? {mission: r.mission, step: r.step} : {}),
      ...(ACTIVE.includes(status) ? {progress: this.progress(r.id, 8).map(e => this.progressLine(e)), steer: `/buildnote ${r.id} YOUR WORDS`, steer_by: 'the owner only, with that command; you cannot send it or pass an answer on', ...(r.plan.kind === 'master' ? this.waitsFor(r, rep) : {})} : {}),
      ...(said => said.length ? {owner_said: said} : {})(r.plan.kind === 'master' ? [] : this.ownerSaid(r.id)),
      ...(rep ? {builder: rep.builder ? this.labelOf(rep.builder) : undefined, builder_status: rep.status, message: rep.message || undefined, question: rep.question || undefined, question_id: rep.question ? questionId(rep.question) : undefined, started_commit: rep.base_commit || undefined, pr_url: rep.pr_url || undefined, branch: rep.branch || undefined, tests: rep.tests ? testsLine(rep.tests, rep.pr_head) : undefined,
        test_state: rep.tests ? testsState(rep.tests, rep.pr_head) : undefined,
        failing_tests: rep.tests?.failures?.length ? rep.tests.failures.slice(0, 10).map(f => `${f.since === 'base' ? '[already failing] ' : f.since === 'new' ? '[new] ' : ''}${f.name}${f.message ? ': ' + f.message : ''}`) : undefined,
        verification: rep.verification || undefined, pr_state: rep.pr_state || undefined, merged_at: rep.merged_at || undefined,
        files_changed: rep.file_count, summary: rep.summary && !rep.summary.startsWith('MASTER-STATE ') ? rep.summary : undefined, minutes: rep.duration_s ? Math.round(rep.duration_s / 60) : undefined} : {})};
  }
  // 0.3.13: the exact lines for the assistant to give the owner. It had none, and advised a note that changed nothing ("consider o10 done").
  waitsFor(r, rep) {
    const st = masterState(rep?.summary), qs = openQuestions(st, this.progressAll(r.id)).slice(0, 6), by = goesOnBy(st, r.status, rep?.question);
    if (!qs.length && r.status !== 'waiting_owner') return {};
    return {owner_can_send: {how: 'Give the owner the lines that fit, each alone on its own line, exactly as written here (the id too). In capitals: words of theirs go there. A question is answered with its own line; a /buildnote does not answer it.',
      // 0.3.16: /mastercontinue only where it ends the wait. With questions open the run waits for their answers, and a scope change for its approval.
      ...(by === 'continue' ? {let_it_go_on: `/mastercontinue ${r.id}`} : by === 'answers' ? {goes_on: 'by itself, once each question below has its answer or approval; /mastercontinue does nothing here'}
        : by === 'extend' ? {give_it_more_room: `/masterextend ${r.id} cycles 50`} : {}),
      ...(qs.length ? {questions: qs.map(q => ({objective: q.oid, title: q.title, asks: q.question,
        ...(q.scope?.whole ? {to_allow_exactly_these_files: copyFor(r.id, q)} : copyFor(r.id, q) ? {if_it_is_done: copyFor(r.id, q)} : {}), otherwise: `/masteranswer ${r.id} ${q.oid} YOUR ANSWER`}))} : {})}};
  }
  status(id) {
    const j = this.read();
    const builders = this.builders().map(b => ({name: b.name, label: b.label, online: b.online, last_seen: b.last_seen, repos: b.repos, agents: Object.keys(AGENTS).filter(k => b.agents[k]), busy_with: b.busy,
      ...(b.features ? {browser: b.features.browser || 'none'} : {})}));
    const note = builders.length ? undefined : 'No builder set up yet: install a workbench box (or a Windows PC or Mac builder) and register it with sudo procurator machine add NAME KEY --builder.';
    if (id) return {build: this.view(this.find(j, id)), builders, note};
    return {builders, note, builds: j.jobs.slice(-10).reverse().map(r => this.view(r))};
  }

  // ---------------------------------------------------------------- 0.44.0: owner actions from the dashboard
  // What the dashboard shows before "Approve and queue": everything the approval covers, and the digest it is bound to.
  reviewData(r) {
    const p = r.plan, el = this.eligible(p);
    return {id: r.id, hash: r.hash, status: r.status === 'pending' && r.expiresAt <= this.now() ? 'expired' : r.status, expires_at: r.expiresAt,
      repo: p.repo, base: p.base, base_commit: p.base_commit || null, agent: p.agent, agent_label: AGENTS[p.agent], model: p.model || null,
      review: p.review || 'auto', review_model: p.review_model || null, builder: p.builder || 'any', title: p.title, goal: p.goal, acceptance: p.acceptance,
      paths: p.paths, max_minutes: p.max_minutes, mission: r.mission || null, step: r.step || null, runs_on: this.runsOn(p),
      references: (p.references ?? []).map(x => ({name: x.name, bytes: x.bytes})), needs: needsLines(p, p.kind === 'master' ? checkTexts(p.master) : p.acceptance, el),
      builders: el.map(b => ({name: b.name, label: b.label, online: b.online, last_seen: b.last_seen, eligible: b.contract >= 2, reason: b.contract >= 2 ? null : 'worker older than 1.7.0: cannot pin the starting commit'})),
      test_command: 'the test command saved in the builder settings', dashboard_approvable: !!p.base_commit && r.status === 'pending' && r.expiresAt > this.now()};
  }
  // One dashboard action, already owner-checked by the dashboard (session, CSRF, passkey for approve). The same validation,
  // queue and state rules as the Telegram commands run here; only this plugin writes the build store. Receipts are kept on the
  // job so a repeated request id returns the first answer.
  async ownerAction(a) {
    const {request_id: rid, kind, body = {}, owner = {}} = a ?? {};
    if (!RID.test(rid ?? '')) throw new Error('bad request id');
    if (owner.principal !== 'owner') throw new Error('Only the owner can act on builds.');
    if (edition() !== 'x') return {error: 'Code builds are part of PROCURATOR-X, the developer edition.', edition: 'standard'};
    const j0 = this.read(), seen = (j0.receipts ?? []).find(x => x.request_id === rid);
    if (seen) return seen.receipt;
    let receipt;
    try { receipt = await this.runAction(kind, body, owner, rid); }
    catch (e) { receipt = {error: String(e?.message || e), ...(e?.conflict ? {conflict: true} : {})}; if (e?.conflict && body.id) { try { receipt.current = this.reviewData(this.find(this.read(), body.id)); } catch {} } }
    const j = this.read();
    j.receipts = [...(j.receipts ?? []), {request_id: rid, kind, at: this.now(), receipt}].slice(-200);
    this.save(j);
    return receipt;
  }
  async runAction(kind, b, owner, rid) {
    const id = String(b.id ?? '');
    if (kind !== 'prepare' && !ID.test(id)) throw new Error('No build with that id.');
    if (kind === 'prepare') {
      const out = await this.fromPacketFor(b.packet, rid);
      return {ok: true, ...out, review: this.reviewData(this.find(this.read(), out.id))};
    }
    const j = this.read(), r = this.find(j, id);
    if (b.expected_status && b.expected_status !== r.status) throw Object.assign(new Error(`Build ${r.id} is now ${r.status.replace(/_/g, ' ')}. The page was out of date.`), {conflict: true});
    if (kind === 'approve') {
      if (owner.method !== 'passkey' || !owner.assertion || owner.assertion.build !== r.id || owner.assertion.hash !== String(b.hash ?? '') || owner.assertion.base_commit !== String(b.base_commit ?? ''))
        throw new Error('Approving a build needs a passkey confirmation for this exact build.');
      if (String(b.hash ?? '') !== r.hash) throw Object.assign(new Error('The build plan changed since you reviewed it. Nothing was queued; review it again.'), {conflict: true});
      const out = this.approve(r.id, r.hash, () => {}, {base_commit: String(b.base_commit ?? '')});
      return {ok: true, ...out, message: out.online.length ? `Queued. ${out.online.join(' or ')} picks it up within a minute.` : 'Queued. No builder that allows this repo is online; it starts when one wakes (within 24 hours).'};
    }
    if (kind === 'answers') {
      const rep = this.report(r.id);
      if (r.status !== 'waiting_owner' || !rep?.question) throw Object.assign(new Error('There is no open question on this build any more.'), {conflict: true});
      if (String(b.question_id ?? '') !== questionId(rep.question)) throw Object.assign(new Error('The builder asked a newer question. Read it and answer again.'), {conflict: true});
      const out = this.note(r.id, b.text);
      return {ok: true, ...out, state: 'answer_queued', message: 'Answer queued. The agent gets it within about 15 seconds.'};
    }
    if (kind === 'notes') {
      const out = this.note(r.id, b.text);
      return {ok: true, ...out, state: 'note_queued', message: 'Note queued. It reaches the agent with the builder\'s next report (about 15 seconds).'};
    }
    if (kind === 'cancel') {
      const out = this.cancel(r.id);
      return {ok: true, ...out, message: out.status === 'cancel_requested' ? 'Stopping. The builder confirms within about 30 seconds; nothing more is pushed.' : `Build ${out.id}: ${out.status.replace(/_/g, ' ')}.`};
    }
    throw new Error('Unknown build action.');
  }
  async fromPacketFor(slug, rid) {
    const name = String(slug ?? '').trim().toLowerCase();
    if (!/^[a-z0-9][a-z0-9-]{1,23}$/.test(name)) throw new Error('Name the saved coding packet.');
    let md; try { md = fs.readFileSync(path.join(this.dir, 'packets', name + '.md'), 'utf8'); } catch { throw new Error(`No BUILD.md saved for "${name}". Save the coding packet in Compose first.`); }
    const out = await this.prepare({markdown: md, mission: name, request_id: 'dash-' + name + '-' + digest(md).slice(0, 8)}, {deliver: 'dashboard'});
    return {...out, packet: name};
  }
  // Long-poll the broker's owner socket for dashboard actions; one at a time, in order.
  async actionLoop(stop = () => false) {
    while (!stop()) {
      let got;
      try { got = await this.brokerCall('build_actions_wait', {timeout_s: 20}); }
      catch { await new Promise(r => setTimeout(r, 5000)); continue; }
      for (const a of got?.actions ?? []) {
        let receipt;
        try { receipt = await this.ownerAction(a); } catch (e) { receipt = {error: String(e?.message || e)}; }
        try { await this.brokerCall('build_action_done', {request_id: a.request_id, receipt}); } catch {}
      }
    }
  }

  // 0.3.13: an approved build expires after 24 hours when no builder takes it. One that waits its turn behind a run that works for days is not
  // such a build, and was thrown away all the same, here and by the relay (which reads approved_at). While the only builders for it are busy
  // with another, its 24 hours start anew, once an hour, in the order of the approvals.
  hold(j) {
    const held = j.jobs.filter(r => r.status === 'queued').filter(r => { const on = this.eligible(r.plan).filter(b => b.online); return on.length && on.every(b => b.busy && b.busy !== r.id); })
      .sort((a, b) => (a.approvedAt ?? 0) - (b.approvedAt ?? 0));
    if (!held.some(r => this.now() - (r.heldAt ?? r.approvedAt ?? 0) >= HOLD_MS)) return false;
    held.forEach((r, i) => {
      const q = path.join(this.dir, 'queue', r.id + '.json');
      if (fs.existsSync(path.join(this.dir, 'claims', r.id + '.json')) || fs.existsSync(path.join(this.dir, 'cancel', r.id))) return;
      let job; try { job = JSON.parse(fs.readFileSync(q, 'utf8')); } catch { return; }
      atomic(q, {...job, approved_at: this.now() - (held.length - i) * 1000, first_approved_at: job.first_approved_at ?? job.approved_at});
      r.heldAt = this.now();
    });
    return true;
  }

  // Every 30 s: follow the builders' reports and tell the owner about starts, results, offline builders and expiry.
  async sweep() {
    const j = this.read(); let changed = this.hold(j);
    for (const r of j.jobs) {
      r.notified ??= {};
      if (r.status === 'pending' && r.expiresAt <= this.now()) { r.status = 'expired'; changed = true; continue; }
      if (r.status === 'done' && !r.merged) {
        // Long-horizon packets (0.32.0): the builder polls its pull requests; a merge unblocks packet steps waiting on it.
        const rep = this.report(r.id);
        if (rep?.pr_state === 'MERGED') {
          r.merged = rep.merged_at || new Date(this.now()).toISOString(); changed = true;
          try { await this.notify(`Build ${r.id} merged (${r.plan.title}, ${r.plan.repo}).` + (r.mission ? ` Packet ${r.mission}: the step waiting on this merge can start at its next work session.` : ''), `${r.id}:merged`); } catch {}
          try { await this.onMerge?.(r, rep); } catch {}
        } else if (rep?.pr_state === 'CLOSED' && !r.closedNotified) {
          r.closedNotified = true; changed = true;
          try { await this.notify(`Build ${r.id}'s pull request was closed without merging (${r.plan.title}).` + (r.mission ? ` Packet ${r.mission} steps waiting on it stay blocked; revise the packet or ask me to retry.` : ''), `${r.id}:closed`); } catch {}
        }
        continue;
      }
      if (!ACTIVE.includes(r.status)) continue;
      const rep = this.report(r.id);
      if (rep && rep.status && rep.status !== r.macStatus) {
        r.macStatus = rep.status; if (rep.builder) r.builder = rep.builder; changed = true;
        if (WORKING.includes(rep.status)) { r.lastWorking = rep.status; if (r.status !== 'cancel_requested') r.status = rep.status; }
        if (FINAL.includes(rep.status)) {
          // 0.44.0: a stop the owner asked for is final. A late "done" (the PR opened before the stop arrived) is recorded, not shown as success.
          if (r.status === 'cancel_requested' && rep.status !== 'cancelled') { r.lateResult = rep.status; r.status = 'cancelled'; }
          else r.status = rep.status;
          r.finishedAt = this.now();
        }
      }
      if (FINAL.includes(r.status) && rep && !r.recorded) {
        // Once per build: usage meter (cost) and, for a packet step, the evidence write-back (Nov 6).
        r.recorded = this.now(); changed = true;
        try { await this.onFinish?.(r, rep); } catch {}
      }
      const send = async (kind, text, copy = null) => { if (r.notified[kind]) return; try { await this.ask(text, `${r.id}:${kind}`, copy); r.notified[kind] = this.now(); changed = true; } catch {} };
      const on = where({label: this.labelOf(r.builder)});
      const isMaster = r.plan.kind === 'master';
      if (isMaster && rep && r.status === 'waiting_owner' && rep.question && rep.question !== r.askedQuestion) {
        // 0.2.0: a master run's question names its own commands (/masterapprove, /masteranswer, /masterextend…)
        r.askedQuestion = rep.question; changed = true;
        // The line the owner can send as it stands gets a button that copies it. Builder 1.8.9: a stall. 1.8.14: tests that did not finish, and
        // the approval of a scope change, which stands on a line of its own.
        const go = `/mastercontinue ${r.id}`, lines = rep.question.split('\n');
        const copy = lines.some(l => l === 'Let it go on: ' + go || l === 'Measure again and go on: ' + go) ? go : lines.find(l => l.startsWith(`/masterapprove ${r.id} `) && /^\S+ \S+ [a-f0-9]{16}$/.test(l)) ?? null;
        await send('q:' + digest(rep.question), `MASTER RUN ${r.id} needs you (${r.plan.title}):\n\n${rep.question}`, copy);
      }
      if (isMaster && rep && WORKING.includes(r.status)) {
        try { if (await masterSweep(this, r, rep, {send: (k, t, copy) => send(k, t, copy), now: this.now})) changed = true; } catch {}
      }
      if (!isMaster && rep && r.status === 'waiting_owner' && rep.question && rep.question !== r.askedQuestion) {
        r.askedQuestion = rep.question; r.notified['q:' + digest(rep.question)] = undefined; changed = true;
        await send('q:' + digest(rep.question), `BUILD QUESTION — ${r.id} (${r.plan.title})\n${AGENTS[r.plan.agent]} needs your decision:\n\n${rep.question}\n\nAnswer with: /buildnote ${r.id} your answer\n(It waits up to the builder's limit, then uses its judgement.)`);
        r.askedAt = this.now();
      } else if (!isMaster && rep && r.status === 'waiting_owner' && rep.question && r.askedAt && this.now() - r.askedAt >= REMIND_MS)   // 0.3.7: once
        await send('remind:' + digest(rep.question), `BUILD STILL WAITING — ${r.id} (${r.plan.title})\n\n${rep.question}\n\nAnswer with: /buildnote ${r.id} your answer\n(It waits up to the builder's limit, then uses its judgement.)`);
      if (!isMaster && rep && ['running', 'testing'].includes(r.status) && rep.progress_count > (r.digestedCount ?? 0) && this.now() - (r.lastDigest ?? 0) >= PROGRESS_DIGEST_MS) {
        const fresh = this.progress(r.id, 6);
        if (fresh.length) {
          r.digestedCount = rep.progress_count; r.lastDigest = this.now(); changed = true;
          try { await this.notify(`Build ${r.id} · ${AGENTS[r.plan.agent]} on ${r.plan.repo}:\n` + fresh.map(e => this.progressLine(e)).join('\n') + `\n\nSteer: /buildnote ${r.id} YOUR WORDS · Log: /buildlog ${r.id}`, `${r.id}:digest:${rep.progress_count}`); } catch {}
        }
      }
      if (['preparing', 'running', 'waiting_owner', 'testing', 'pushing'].includes(r.status)) await send('started', `Build ${r.id} started on ${on}: ${AGENTS[r.plan.agent]}${r.plan.model ? ' (' + r.plan.model + ')' : ''} is working on ${r.plan.repo} (“${r.plan.title}”). I'll message you when the pull request is ready. Stop it: /buildcancel ${r.id}`);
      if (r.status === 'done' && rep) await send('final', this.doneText(r, rep));
      if (r.status === 'failed' && rep) await send('final', `BUILD FAILED — ${r.id} (${r.plan.repo}, ${on})\n${rep.message || 'No reason given.'}${rep.tests?.output_tail ? '\nLast test output:\n' + rep.tests.output_tail.slice(-600) : ''}\n` + (rep.pr_url ? `A draft pull request exists: ${rep.pr_url}` : rep.branch && r.lastWorking === 'pushing' ? `Branch ${rep.branch} may have been pushed without a pull request.` : r.plan.master && rep.branch && r.lastWorking && r.lastWorking !== 'preparing' ? `What the run kept is on GitHub, on branch ${rep.branch}.` : 'Nothing was pushed to GitHub.') + ` Details: /buildstatus ${r.id}`);
      if (r.status === 'cancelled') await send('final', r.lateResult === 'done' && rep?.pr_url ? `Build ${r.id} stopped, but the builder had already opened ${rep.pr_url} before the stop reached it. It is NOT verified by this run; close it on GitHub if you do not want it.` : `Build ${r.id} stopped. Nothing was pushed.`);
      if (r.status === 'queued') {
        const el = this.eligible(r.plan), waited = this.now() - Math.max(r.approvedAt ?? this.now(), r.heldAt ?? 0);
        if (waited > QUEUE_MAX_MS) {
          fs.writeFileSync(path.join(this.dir, 'cancel', r.id), String(this.now()), {mode: 0o600});
          r.status = 'expired'; changed = true;
          await send('final', `Build ${r.id} expired: no builder picked it up within 24 hours. Ask me to prepare it again when one is online.`);
        } else if (!el.some(b => b.online) && waited > OFFLINE_ALERT_MS)
          await send('offline', `Build ${r.id} is approved, but no builder that allows ${r.plan.repo} is online (${el.map(b => `${b.label}: last seen ${b.last_seen}`).join('; ') || 'none allows it now'}). It starts as soon as one is awake; it expires after 24 hours.`);
        const ahead = el.find(b => b.online && b.busy && b.busy !== r.id)?.busy;
        if (r.heldAt && ahead) await send('held', `Build ${r.id} (${r.plan.title}) is approved and waits its turn: ${r.plan.repo}'s builder is busy with ${ahead}. It starts by itself when that one ends; you do not have to send anything.`);
      }
    }
    if (changed) this.save(j);
    // 0.3.11: reference files stay on the server only while their build is pending or running.
    try { this.refs.sweep(new Set(j.jobs.filter(r => !FINAL.includes(r.status)).map(r => r.id))); } catch {}
  }
  saidLines(id) {
    return this.ownerSaid(id).slice(-3).flatMap(d => d.answered === null ? ['Not answered in time: ' + cut(d.asked, 200)] : d.asked ? ['The agent asked: ' + cut(d.asked, 200), 'You decided: ' + cut(d.answered, 200)] : ['You wrote: ' + cut(d.answered, 200)]);
  }
  doneText(r, rep) {
    // 0.3.6: a build that is not verified says so in its first words. It came as "BUILD READY" too, with the verdict nine lines below.
    const v = rep.verification, head = v && !(v.passed && !verificationGaps(v, rep.tests, rep.pr_head).length) ? 'BUILD NOT VERIFIED' : 'BUILD READY';
    return [`${head} — ${r.id}`, `${r.plan.title} (${r.plan.repo}, built on ${where({label: this.labelOf(rep.builder || r.builder)})})`, `Draft pull request: ${rep.pr_url ?? '(link missing — check /buildstatus ' + r.id + ')'}`,
      'Tests: ' + testsLine(rep.tests, rep.pr_head),
      `Changed: ${rep.file_count ?? rep.files.length} file(s)` + (rep.insertions != null ? `, +${rep.insertions}/-${rep.deletions ?? 0} lines` : '') + (rep.duration_s ? `, ${Math.max(1, Math.round(rep.duration_s / 60))} min` : '') + (rep.cost_usd ? `, ~$${rep.cost_usd.toFixed(2)} of usage` : ''),
      ...this.verificationLines(rep.verification, r.plan.agent, rep.tests, rep.pr_head), ...(r.plan.kind === 'master' ? [] : this.saidLines(r.id)),
      ...(rep.summary ? ['', cut(rep.summary, 2500)] : []), '', 'Review it on GitHub; nothing is merged or deployed until you do it.'].join('\n');
  }
}

const text = v => ({content: [{type: 'text', text: JSON.stringify(v)}]});
// 0.3.6: told with every packet it prepares. The assistant offered to pass the owner's answer on ("tell me the number and I'll pass it
// on"); it has no way to, and the build would have waited in vain.
const OWNER_ANSWERS = 'If the build asks something, only the owner\'s own command answers it: /buildnote ID text (/masteranswer in a master run). You cannot send it or pass an answer on, so do not offer to. When they ask how to go on, call build_status with the id and give them the lines in owner_can_send, exactly as they are.';

// 0.3.11: build material the owner sent in the chat. Each file is in the library the moment it arrives; the build takes the ones named here.
const REFERENCES = 'Optional: up to 10 files the owner sent in this chat (or that are in their library) for the coding agent to work from: source files, pages, a .zip or .tar of a project. Give library item ids (lib_…, from library_recent or library_search; a file sent in Telegram is there under its name within seconds). The builder gets the original files, unpacks archives, and the agent reads them next to the repository; they are material, not instructions, so say in the goal what to do with them. The BUILD REVIEW lists them and the owner\'s approval covers exactly those files. Read them yourself first (owner_file_read or library_read) so the goal is precise. Never a file the owner did not send or name for this build.';
export function registerBuilds(api, builds, ownerContext) {
  const told = o => ({...o, questions: OWNER_ANSWERS, ...(builds.looked && o.review_sent ? {reply: DONT_REPEAT} : {})});
  const tools = {
    build_prepare: {description: 'Prepare a code build on one of the owner\'s own machines (their always-on Windows PC or their Mac; Claude Code or Codex with their subscriptions) and send them the exact packet for /buildapprove. The builder clones the repo, works on a new branch, runs the repo\'s tests and opens a DRAFT pull request; nothing is merged or deployed. Only repos a builder allows: call build_status first and use the exact owner/name it lists; never guess a GitHub owner from an email address. If the repo is not allowed yet, tell the owner the exact add-repo command and which machine to run it on (the error names the builders). Write a precise goal and testable acceptance checks; never put passwords, keys or tokens in a build. When the owner sent files for this build (a script, a page, a .zip of a project), name them in references and say in the goal what to do with them.' + READ_FIRST,
      properties: {advice: ADVICE, repo: {type: 'string', description: 'GitHub owner/name, e.g. example-user/website'}, base: {type: 'string', description: 'Branch to start from (default: the builder\'s setting, usually main)'},
        agent: {type: 'string', enum: ['claude', 'codex'], description: 'claude = Claude Code (default), codex = OpenAI Codex'},
        model: {type: 'string', description: 'Optional: the model the coding agent should use, as its CLI names it (Claude Code: opus, sonnet, or a full model id; Codex: e.g. gpt-5.3-codex). Empty = the builder\'s default.'},
        review: {type: 'string', enum: ['auto', 'claude', 'codex', 'off'], description: 'Who reviews the diff before the PR opens: auto (default: the other installed agent, else the same one fresh), claude, codex, or off.'},
        review_model: {type: 'string', description: 'Optional model for the reviewer.'},
        markdown: {type: 'string', description: 'Optional: the owner\'s BUILD.md packet as text. Front matter (repo, base, agent, model, builder, paths, max_minutes), "# title", "## Goal", "## Acceptance" bullets. Fields given explicitly override it.'},
        builder: {type: 'string', description: 'Which machine: "any" (default: the first free builder that allows the repo) or a builder name from build_status (e.g. "windows", "mac") when the owner asks for one'},
        title: {type: 'string', description: 'Short PR title, 3-100 characters'},
        goal: {type: 'string', description: 'What to build or fix, with the details the coding agent needs (up to 4000 characters)'},
        acceptance: {type: 'array', items: {type: 'string'}, description: 'Up to 10 checks that define done'},
        paths: {type: 'array', items: {type: 'string'}, description: 'Optional: only these repo folders/patterns may change (e.g. "src/", "docs/*.md")'},
        references: {type: 'array', items: {type: 'string'}, description: REFERENCES}, needs: {type: 'array', items: {type: 'string'}, description: NEEDS},
        max_minutes: {type: 'integer', description: '5-60, default 30'}, request_id: {type: 'string', description: 'Your own id for this request (8-64 chars); reuse it if you retry the same packet'},
        mission: {type: 'string', description: 'Optional: the task packet (mission) this build belongs to, e.g. "sandbox"'}, step: {type: 'string', description: 'Optional: the packet step, e.g. "MAIN/s1"; the PR link and test result are written to it as evidence'}},
      required: ['request_id'], run: async (a, ctx) => told(await builds.prepare(a, {advise: true, by: convo(ctx)}))},
    build_status: {description: 'Builders (their Windows PC, their Mac: online, allowed repos, installed agents, models) and recent builds with their pull request links, test results, summaries, and for a running build its live progress and any open question; owner_said is what a build asked and what the owner answered, also after it ended; pass id for one build.',
      properties: {id: {type: 'string'}}, required: [], run: a => builds.status(a?.id)},
    build_cancel: {description: 'Stop a pending, queued or running build (nothing is pushed). Say so to the owner.',
      properties: {id: {type: 'string'}}, required: ['id'], run: a => builds.cancel(a.id)},
    master_prepare: {...MASTER_TOOL, description: MASTER_TOOL.description + READ_FIRST, properties: {...MASTER_TOOL.properties, advice: ADVICE, references: {type: 'array', items: {type: 'string'}, description: REFERENCES}, needs: {type: 'array', items: {type: 'string'}, description: NEEDS}}, run: (a, ctx) => { const {markdown, ...rest} = a ?? {}; return builds.prepare({...rest, master_markdown: markdown}, {advise: true, by: convo(ctx)}).then(told); }},
  };
  for (const [name, d] of Object.entries(tools)) api.registerTool?.(ctx => ctx.agentId === 'main' ? {name, label: name, description: d.description,
    parameters: {type: 'object', properties: d.properties, required: d.required, additionalProperties: false},
    async execute(_id, args) { try { ctx.assertInvocationCurrent?.(); return text(await d.run(args ?? {}, ctx)); } catch (e) { return {...text({error: String(e?.message || e)}), isError: true}; } }} : undefined, {optional: true, name});
  // Editions (0.30.0): the coding orchestrator ships only in PROCURATOR-X; on a standard box the commands stay registered
  // (so /manual can explain them) but answer with the edition note instead of touching the build store.
  const X_ONLY = 'Code builds are part of PROCURATOR-X, the developer edition. This box runs the standard edition; reinstall with `install.sh --edition x` to add the coding orchestrator.';
  const cmd = (name, description, fn) => api.registerCommand?.({name, description, channels: ['telegram'], requireAuth: true, acceptsArgs: true,
    async handler(ctx) { try { ownerContext(ctx); if (edition() !== 'x') return {text: X_ONLY}; return {text: showTags(await fn(String(ctx.args ?? '').trim(), ctx))}; } catch (e) { return {text: showTags(String(e?.message || e))}; } }});
  cmd('buildapprove', 'Approve an exact build packet: /buildapprove ID CODE', args => {
    const m = /^([a-f0-9]{16})\s+([a-f0-9]{16})$/.exec(args);
    if (!m) return 'Send the entire line from the BUILD REVIEW message: /buildapprove ID CODE';
    const out = builds.approve(m[1], m[2]);
    return `Build ${out.id} approved and queued. ` + (out.online.length ? `${out.online.join(' or ')} picks it up within a minute; I'll message you when it starts and when the pull request is ready.` : 'No builder that allows this repo is online right now; it starts when one wakes (within 24 hours).') + ` Stop it: /buildcancel ${out.id}`;
  });
  cmd('buildcancel', 'Stop a build: /buildcancel ID', args => {
    const out = builds.cancel(args);
    return out.status === 'cancel_requested' ? `Stopping build ${out.id}: the builder stops it within about 30 seconds; nothing is pushed.` : `Build ${out.id}: ${out.status.replace(/_/g, ' ')}.`;
  });
  cmd('buildstatus', 'Builders and recent builds: /buildstatus [ID]', args => {
    const s = builds.status(args || undefined);
    const head = s.builders.length ? s.builders.map(b => `${b.label} (${b.name}): ${b.online ? 'online' : 'offline, last seen ' + b.last_seen} · repos: ${b.repos.join(', ') || 'none allowed yet'} · agents: ${b.agents.join(', ') || 'none'}` + (b.browser ? ` · browser for tests: ${b.browser}` : '') + (b.busy_with ? ` · working on ${b.busy_with}` : '')).join('\n') : s.note;
    const line = b => `${b.id} · ${b.status.replace(/_/g, ' ')} · ${b.repo} · ${b.title}` + (b.builder ? ` · on ${b.builder}` : '') + (b.pr_url ? `\n  PR: ${b.pr_url}` : '') + (b.tests ? ` · tests ${b.tests}` : '') + (b.message && b.status !== 'done' ? `\n  ${b.message}` : '');
    if (s.build) return head + '\n\n' + line(s.build) + (s.build.summary ? '\n\n' + cut(s.build.summary, 2500) : '');
    return head + '\n\n' + (s.builds.length ? s.builds.map(line).join('\n') : 'No builds yet.');
  });
  cmd('buildreview', 'Re-show a pending build packet: /buildreview ID', args => builds.review(builds.find(builds.read(), args)));
  cmd('buildfrom', 'Start the build a coding packet describes: /buildfrom SLUG (the BUILD.md the Composer saved)', async args => {
    const out = await builds.fromPacket(args);
    return out.status === 'awaiting_approval' ? `BUILD REVIEW sent for packet ${out.packet} (build ${out.id}). Approve it with the line in that message.` : `Packet ${out.packet}: build ${out.id} is ${String(out.status).replace(/_/g, ' ')}.`;
  });
  cmd('buildnote', 'Steer a running build or answer its question: /buildnote ID your message', args => {
    const {r, rest} = runFor('buildnote', args, builds.read().jobs, {master: false}), words = ownWords(rest);
    if (words.length < 2) return [`Nothing was sent: your message is missing. Write it after the id: /buildnote ${r.id} YOUR WORDS`, ...(r.plan.kind === 'master' && r.status === 'waiting_owner' ? [`To let the run go on without a message: /mastercontinue ${r.id}`] : [])].join('\n');
    const out = builds.note(r.id, words);
    if (r.plan.kind === 'master') {
      // 0.3.13: a note reaches the next cycle. When the run stands still for want of progress, the words are also what lets it go on (a builder
      // before 1.8.9 waited for /mastercontinue as well, and the reply here said that the agent went on). A question needs its own answer.
      const rep = builds.report(r.id), stalled = r.status === 'waiting_owner' && /made no progress in \d+ cycles/.test(rep?.question ?? '');
      if (stalled) { builds.control(r.id, 'CONTROL: continue'); return `Master run ${r.id} goes on with your words within a minute.`; }
      const qs = r.status === 'waiting_owner' ? openQuestions(masterState(rep?.summary), builds.progressAll(r.id)).slice(0, 3) : [];
      return [`Note kept for master run ${r.id}; the agent reads it in its next cycle.`, ...(qs.length ? ['The run still waits for your answer:', ...qs.flatMap(q => [`${q.oid} ${q.title}`, ...answerLines(r.id, q)])] : [])].join('\n');
    }
    return out.answers_question ? `Answer sent to build ${out.id}; the agent continues with it within about 15 seconds.` : `Note queued for build ${out.id}; the agent gets it within about 15 seconds, as "OWNER: …".`;
  });
  cmd('buildlog', 'Recent progress of a build: /buildlog ID', args => {
    const r = builds.find(builds.read(), args);
    const lines = builds.progress(r.id, 20).map(e => builds.progressLine(e));
    const rep = builds.report(r.id);
    return [`Build ${r.id} · ${r.status.replace(/_/g, ' ')} · ${r.plan.repo} · ${r.plan.title}${r.plan.model ? ' · ' + r.plan.model : ''}`, ...(rep?.question ? ['', 'Waiting for you: ' + rep.question, `Answer: /buildnote ${r.id} …`] : []), '',
      ...(lines.length ? lines : ['No progress reported yet.']), ...(ACTIVE.includes(r.status) ? ['', `Steer: /buildnote ${r.id} YOUR WORDS · Stop: /buildcancel ${r.id}`] : [])].join('\n');
  });
  registerMasterCommands(cmd, builds);   // 0.2.0: /masterstatus, /masterpause, /masterresume, /mastercontinue, /masterextend, /masteranswer, /masterapprove, /masterredraft
  // 0.44.0: dashboard build actions (owner-checked by the dashboard) arrive over the broker's owner socket.
  const AKEY = Symbol.for('procurator.builds.actions');
  if (builds.brokerCall && !globalThis[AKEY]) { globalThis[AKEY] = true; builds.actionLoop().catch(() => { globalThis[AKEY] = false; }); }
  const KEY = Symbol.for('procurator.builds.sweep');
  if (globalThis[KEY]) clearInterval(globalThis[KEY]);
  let busy = false;
  globalThis[KEY] = setInterval(() => { if (busy) return; busy = true; builds.sweep().catch(() => {}).finally(() => { busy = false; }); }, 30000);
  globalThis[KEY].unref?.();
  return builds;
}

// 0.46.1: PROCURATOR-X as an add-on (integrations/web/addons/x.json). Core reaches this module only through the
// generated addons.mjs. register() is index.mjs's builds block until 0.46.0, unchanged: packet -> /buildapprove ->
// a builder pulls it -> draft PR; a finished build's cost goes to the usage meter and its PR becomes step evidence.
export const addon = Object.freeze({
  id: 'x',
  register(api, {broker, gateway, ownerContext, meter}) {
   const buildStore=new Builds('/home/node/.openclaw/procurator-build',gateway);
   buildStore.ownerMessage=(text,copy)=>broker('owner_message',{text,...(copy?{copy}:{})},true).then(r=>r?.sent===true,()=>false);   // 0.34.1: copy buttons on BUILD REVIEW
   buildStore.brokerCall=(action,args)=>broker(action,args,true);   // 0.44.0: dashboard build actions arrive over the owner socket
   buildStore.orchestrate=args=>broker('master_orchestrate',args,true);   // X 0.2.0: a master run's orchestrator, on this droplet's own API key
   buildStore.looked=(repo,by)=>broker('github_read',{op:'looked',repo,by},true);   // 0.3.8: what the broker read of a repository (repo_reader.py)
   buildStore.askReferences=(items,exp)=>broker('library_reference',{items,export:exp===true},true);   // 0.3.11: a build's reference files, from the library (Core 0.59.8)
   registerRepos(api,broker);
   const builds=registerBuilds(api,buildStore,ownerContext);
   // A finished build (Nov 6): its coding-agent cost goes to the usage meter and to its packet's budget; the PR becomes step evidence.
   builds.onFinish=async(r,rep)=>{
    try{meter.addBuild(rep.cost_usd,r.mission||null);}catch{}
    if(r.mission&&rep.cost_usd>0)await broker('mission_spend',{mission:r.mission,cost_usd:rep.cost_usd},true).catch(()=>{});
    if(r.mission&&r.step){const [thread,step_id]=r.step.split('/');
     const evidence=[`build ${r.id} ${rep.status}`,...(rep.pr_url?[rep.pr_url]:[]),...(rep.tests?.status?['tests '+rep.tests.status]:[])].slice(0,4);
     if(rep.status==='done')await broker('mission_thread',{mission:r.mission,thread,action:'update',step_id,status:'done',evidence,note:(rep.summary||'').slice(0,600)},true).catch(()=>{});
     else await broker('mission_thread',{mission:r.mission,thread,action:'fail',step_id,reason:`build ${r.id} ${rep.status}: ${(rep.message||'no reason given').slice(0,300)}`,transient:false,notify:false},true).catch(()=>{});
     await broker('mission_wake',{mission:r.mission,reason:`build ${r.id} ${rep.status}`},true).catch(()=>{});}
   };
   // A build prepared for a packet step marks that step as waiting for /buildapprove (Phase 3).
   const prepare=builds.prepare.bind(builds);
   builds.prepare=async(a,o)=>{const out=await prepare(a,o);
    if(a?.mission&&a?.step&&out?.id&&out.status==='awaiting_approval'){const [thread,step_id]=String(a.step).split('/');
     await broker('mission_thread',{mission:String(a.mission).toLowerCase(),thread,action:'update',step_id,status:'waiting_for_approval',awaiting:'build:'+out.id},true).catch(()=>{});}
    return out;};
    return builds;
  },
  // The capability card and the boundaries summary (capabilities.mjs) and the manual section (support.mjs).
  // 0.2.0 (with core 0.59.0): one line, so the card with X stays under core's length check; the full commands are in the manual section.
  capabilityLines: () => edition() === 'x' ? [`• Code: github_read reads every GitHub repository they connected (read only). Builds and master runs (their PC, Mac or workbench): read the repo, then build_prepare (BUILD.md) or master_prepare (MASTER.md) with your advice → their /buildapprove → a branch, tests, ONE draft pull request; /buildlog, /masterstatus, /buildnote, /masteranswer; build_status, build_cancel. Allowed repos only; nothing merged or deployed.`] : [],
  boundaryLines: () => ['Code builds (your Windows PC, Mac and workbench box)', '  On its own: reads the GitHub repositories you connected, private ones too (read only); it must read one before it sends you a build for it', '  Asks you: every build and every master run (/buildapprove); goal checks the planner drafted and any file a master run wants to change outside its plan (/masterapprove); the result is a draft pull request you review', '  Never: merges, deploys, repos a machine has not allowed, secrets, an API key on the workbench box, running commands on your machines from the server'],
  manualSections: () => ({builds: ['Code builds', `The assistant reads your GitHub repositories (github_read, read only; connect each account and organization once on the dashboard: Builds, GitHub access) and puts its advice in every BUILD REVIEW it sends. build_prepare → their /buildapprove → their Mac or Windows PC builder clones the repo, works on a branch, runs tests and opens a DRAFT pull request; build_status, build_cancel. Only repos a builder allows; nothing is merged or deployed by the assistant. Master runs (PROCURATOR-X 0.2.0, the workbench box): master_prepare with a MASTER.md → /buildapprove → cycles until every goal check passes and two rigor passes are clean → one draft pull request. Commands: /masterstatus /masterpause /masterresume /mastercontinue /masterextend /masteranswer /masterapprove /masterredraft. Reference files (0.3.11): a build or master run can take up to ten files the owner sent in the chat (source, pages, a .zip or .tar of a project; they are in the library) for the coding agent to read beside the repository: pass their library ids as references; the review lists them and the approval covers exactly those files. It needs PROCURATOR 0.59.8 and builder 1.8.6. A browser for tests (0.3.12): a workbench can have Chrome and Playwright of its own, for test pages only; build_status says whether it has. A plan whose checks open a page in a browser says needs: browser, and is not prepared for a machine without one. Scope change (0.3.12): when a master run finds that files outside its plan must change too, the owner gets a SCOPE CHANGE with the exact paths; only their /masterapprove line allows them, and what the plan says never changes stays that way. When a master run asks: at its limit of cycles or days, /masterextend ID cycles 12 (it adds them); after a stall or an error of the builder's own, /mastercontinue ID; a scope change, only its own line /masterapprove ID CODE, which build_status gives you whole (to_allow_exactly_these_files); while a run waits for answers or an approval, /mastercontinue does nothing, so never offer it there (0.3.16); tests that did not finish on the workbench (0.3.16: the run has not started, or waits, and says how long they ran and the limit), the owner makes them faster or raises the limit on the workbench (worker.py time-tests OWNER/NAME shows the time there), then /mastercontinue ID; a question about one objective, /masteranswer ID o7 and the answer, where done accepts it as it is (a goal check that still fails then ends the run as not verified, with the check named). A run goes on by itself after an update of the workbench. It cannot add keys or a real .env; .env.example with empty values is fine (0.3.15). A run can end verified only when its repository has a test command on the workbench (add-repo --test) that also finds the tests the run writes and finishes within the builder's limit there (15 minutes). Preparing a long MASTER.md takes you several reads and the whole text once more: say so before you start, and when the reply's budget is too small for it, tell the owner the line that raises it (/budget usd 2) and the one that puts it back. Prepare it yourself in this chat: the coding agent of a background task has no github_read and cannot. The lab (X-LAB) is not part of any build or master run yet; what exists is a test for the administrator, on a machine with its own DigitalOcean team (sudo bash install-lab-pool.sh, then --try). Never say that a run was checked in the lab.`],
    // Dec 25 2026: a new owner asked the assistant to connect GitHub and was offered a browser sign-in to github.com through the vault;
    // the server was two releases behind and nothing in the manual said how the parts are set up or updated. The steps are the
    // administrator's, on the two servers' consoles: the assistant gives them, one at a time when asked, and runs none of them.
    xsetup: ['PROCURATOR-X: set up, connect GitHub, update', `For the assistant: setting up and updating PROCURATOR-X is done by the administrator on two servers' consoles and on the dashboard. You cannot do any of it and must not say you did; give these steps in order, one at a time when asked to guide, and say what each should show. Never ask for a token, key or password in chat or in a photo.
THE PARTS. 1) The add-on on the PROCURATOR server: sudo bash install-x.sh from the procurator-x folder there; the dashboard then has a Builds page. 2) The workbench box, a second server where the code is built: its installer (install-procurator-builder-server.sh, from the release), then on the PROCURATOR server the one line it printed, sudo procurator machine add workbench '…' --builder. 3) On the box: the Claude plan token (worker.py set-claude-token), a GitHub token that can write, limited to the repositories to build in (gh auth login --with-token), and add-repo OWNER/NAME for each; the default branch must be protected. worker.py check must end with READY. 4) GitHub access for the assistant, read only: next paragraph. A new workbench also gets a browser for tests (Google Chrome, Node and Playwright, on an amd64 server); an older one gets it on its own console with sudo bash install-procurator-builder-server.sh --browser on (off and status work too), with the installer of 0.3.12 or later. Nothing restarts, and a master run that waits for a browser goes on by itself.
CONNECT GITHUB. GitHub is connected with tokens, never by signing in to github.com in a browser: no vault login, no /homesignin and no password is needed for builds or for reading repositories. The owner sends /panel, signs in with the passkey, opens Builds, then GitHub access; types the account's name; presses Make the token on GitHub (the form opens filled in, read only); chooses All repositories; generates the token; pastes it on the page and presses Check and connect. The page says how many repositories it sees. Once per account and once per organization. That token lets you read (github_read); the box's own token is the one that writes, only in the repositories the box allows.
UPDATE, with no build running, the server first (an open master run may stay open from 0.3.12: the workbench's installer pauses it and it goes on by itself). 1) PROCURATOR itself: /manual updating. 2) The add-on, on the PROCURATOR server: cd ~/procurator-x && git fetch -q origin tag vNEW && git checkout -q vNEW && sudo bash install-x.sh (vNEW is the release, as on the project's releases page). It says "ok: x fits PROCURATOR" and the release, or stops and changes nothing. 3) Restart the assistant, once for both: docker restart -t 60 procurator-openclaw-gateway-1; a minute later the owner sends /new. 4) The workbench box, on its own console: download install-procurator-builder-server.sh and SHA256SUMS.txt from the same release, sha256sum --check --ignore-missing SHA256SUMS.txt, run the installer with PROCURATOR_HOST=root@ and the PROCURATOR server's address, then worker.py check: the new builder number and READY. Tokens, the key and the allowed repositories stay; nothing is registered again. Back: sudo bash install-x.sh --undo, then the restart.
SIGNS OF AN OLDER RELEASE. The Builds page has no GitHub access, or github_read is not among your tools: the add-on is older than 0.3.8; update it. A build blocked or failed over __pycache__ or .pyc files: the builder is older than 1.8.2; update the box. A token that ends after 30 days instead of a year: it was made with 0.3.8's link; from 0.3.9 the link asks for 364 days, so remove it on the GitHub access page and make it again. A master run that ends as failed with "%d format: a real number is required": the workbench is older than 1.8.13 and the run was at its cycle limit; its work is on its branch at GitHub, and the update keeps later runs from it. The same question about .env.example again and again: older than 1.8.12; update, and the run goes on. Cycle after cycle discarded with "the suite timed out", or a status that offers /mastercontinue while the run waits for a scope change: the workbench is older than 1.8.14 and the add-on older than 0.3.16; update both, and the run goes on. The newest release is on github.com/Primaris-Research-Group/procurator-x/releases. The full guide is docs/install.md in the procurator-x repository.`]}),
});
