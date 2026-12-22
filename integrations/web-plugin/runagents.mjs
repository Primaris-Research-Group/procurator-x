// v0.4.0 plan, MA-02: one conversation per approved Master Run, and the X home conversation.
//
// After an approval is saved (jobs.json says queued, approvedAt set), the run's thread is created or found on Core's
// conversations (broker conv_thread_ensure, keyed by owner and this job ID), so a retry, a restart or a duplicate approval
// callback keeps one thread, and a second run on the same repository gets its own. The X home thread is created the same way
// once conversations are on.
//
// Out of the builder's path: nothing here runs inside approve() or a claim. An approval schedules enrollment and returns; a
// failure is retried by the next reconcile (at start, then every five minutes), which also enrolls runs approved while the
// gateway was down. It calls only conv_status, conv_thread_ensure and, for a run that ended, conv_session_bind and
// conv_shared_save (MA-03: the run's outcome, once): it never creates, approves, steers or cancels a build.
// On a Core without conversations, or with them off, it does nothing.
import fs from 'node:fs';
import path from 'node:path';
const ID = /^[a-f0-9]{16}$/;
const FINAL = new Set(['done', 'failed', 'cancelled']);
const PR = /^https:\/\/github\.com\/[A-Za-z0-9-]{1,39}\/[A-Za-z0-9._-]{1,100}\/pull\/\d{1,7}$/;
const SKIP = new Set(['pending', 'rejected', 'expired']);
export const RECONCILE_MS = 5 * 60000;

export class RunAgents {
  constructor({builds, call, now = () => Date.now(), log = m => console.log('[procurator-x] ' + m)}) {
    Object.assign(this, {builds, call, now, log});
    this.enrolled = new Map();          // job id -> thread id, this process
    this.home = null;
    this.state = {checkedAt: 0, on: false};
  }
  // Core's conversations, asked at most once a minute. An older Core answers "unknown action": off.
  async available() {
    if (this.now() - this.state.checkedAt < 60000) return this.state.on;
    let on = false;
    try { on = (await this.call('conv_status', {}, true))?.on === true; } catch { on = false; }
    this.state = {checkedAt: this.now(), on};
    return on;
  }
  eligible(r) {
    return !!r && ID.test(String(r.id || '')) && r.plan?.kind === 'master' && !!r.approvedAt && !SKIP.has(r.status);
  }
  async enroll(r) {
    if (!this.eligible(r)) return null;
    if (this.enrolled.has(r.id)) return this.enrolled.get(r.id);
    if (!(await this.available())) return null;
    const t = await this.call('conv_thread_ensure', {role: 'run', job: r.id, title: String(r.plan.title || '').slice(0, 200),
      ...(typeof r.plan.project === 'string' && /^[a-z0-9][a-z0-9._-]{0,63}$/.test(r.plan.project) ? {project: r.plan.project} : {})}, true);
    if (t?.id) { this.enrolled.set(r.id, t.id); this.log(`run ${r.id} has its conversation (${t.id})`); }
    return t?.id || null;
  }
  // Called by approve's wrapper: scheduled, never awaited by the approval.
  approved(id) {
    setTimeout(() => { void this.enrollId(id).catch(e => this.log('run ' + id + ': conversation not created yet (' + String(e?.message || e).slice(0, 120) + '); the next reconcile tries again')); }, 0).unref?.();
  }
  async enrollId(id) {
    const r = (this.builds.read().jobs || []).find(x => x.id === id);
    return this.enroll(r);
  }
  async reconcile() {
    if (!(await this.available())) return {on: false, enrolled: 0};
    if (!this.home) {
      try { this.home = (await this.call('conv_thread_ensure', {role: 'x', title: 'PROCURATOR-X'}, true))?.id || null; } catch { }
    }
    let n = 0, failed = 0;
    for (const r of this.builds.read().jobs || []) {
      if (!this.eligible(r) || this.enrolled.has(r.id)) continue;
      try { if (await this.enroll(r)) n++; } catch { failed++; }
    }
    const published = await this.publishOutcomes();
    return {on: true, enrolled: n, failed, home: this.home, published};
  }
  // MA-03: a run that ended tells the owner's other conversations how, once, as an outcome fact of its own run (its session
  // saves it, so it is scoped to that run and its project). Facts only: nothing here touches the build.
  outcomesFile() { return this.builds.dir ? path.join(this.builds.dir, 'conv-outcomes.json') : null; }
  readPublished() { try { return new Set(JSON.parse(fs.readFileSync(this.outcomesFile(), 'utf8'))); } catch { return new Set(); } }
  async publishOutcomes() {
    const file = this.outcomesFile(); if (!file) return 0;
    const done = this.readPublished(); let n = 0;
    for (const r of this.builds.read().jobs || []) {
      if (!this.eligible(r) || !FINAL.has(r.status) || done.has(r.id) || !this.enrolled.has(r.id)) continue;
      const rep = (() => { try { return this.builds.report?.(r.id) || {}; } catch { return {}; } })();
      const pr = PR.test(String(rep.pr_url || '')) ? ' Draft PR: ' + rep.pr_url + '.' : '';
      const text = `Master Run ${r.id} (${String(r.plan.title || '').slice(0, 120)}) ended: ${r.status}.${pr}`.slice(0, 400);
      try {
        const s = await this.call('conv_session_bind', {thread: this.enrolled.get(r.id)}, true);
        const out = await this.call('conv_shared_save', {session: s.session_key, kind: 'outcome', text}, false);
        if (out?.saved) { done.add(r.id); n++; }
      } catch { }
    }
    if (n) { try { const tmp = file + '.tmp'; fs.writeFileSync(tmp, JSON.stringify([...done].slice(-500)), {mode: 0o600}); fs.renameSync(tmp, file); } catch { } }
    return n;
  }
}

// The approval stays exactly as it was; enrollment follows it.
export function withRunAgents(builds, agents) {
  const approve = builds.approve.bind(builds);
  builds.approve = (...args) => {
    const out = approve(...args);
    try { if (out?.status === 'queued' && out.id) agents.approved(out.id); } catch { }
    return out;
  };
  return builds;
}
