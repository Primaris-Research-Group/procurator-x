// v0.4.0 plan, MA-02: one conversation per approved Master Run, and the X home conversation.
//
// After an approval is saved (jobs.json says queued, approvedAt set), the run's thread is created or found on Core's
// conversations (broker conv_thread_ensure, keyed by owner and this job ID), so a retry, a restart or a duplicate approval
// callback keeps one thread, and a second run on the same repository gets its own. The X home thread is created the same way
// once conversations are on.
//
// Out of the builder's path: nothing here runs inside approve() or a claim. An approval schedules enrollment and returns; a
// failure is retried by the next reconcile (at start, then every five minutes), which also enrolls runs approved while the
// gateway was down. It calls only conv_status and conv_thread_ensure: it never creates, approves, steers or cancels a build.
// On a Core without conversations, or with them off, it does nothing.
const ID = /^[a-f0-9]{16}$/;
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
    return {on: true, enrolled: n, failed, home: this.home};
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
