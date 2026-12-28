// Reference files for a build or a master run (X 0.3.11, Dec 26 2026).
// The owner sends build material in the chat: a script, a page, a .zip of a project. PROCURATOR keeps each file in its library
// (Core 0.59.8 also opens archives and reads source in any common encoding). A build may take up to ten of them along:
//   1. the plan names library items (references: lib_…); the broker says what each one is (library_reference, owner socket)
//      and hands the original over through the inbox folder, never through the socket;
//   2. the plan the owner approves lists each file by name, size and sha256, so the approval code covers exactly those bytes;
//   3. the files wait in the build store (refs/<build id>/<n>, written here only); the relay gives them to the builder that
//      claimed the build, after checking them against the plan again (build-relay.py ref);
//   4. the builder unpacks them outside the clone and tells the agent where they are (worker.py 1.8.6).
// A file is material for the agent, never instructions; nothing here lets the assistant reach a file its conversation may not read.
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';

export const REF_ID = /^lib_[a-f0-9]{12}$/;
export const REF_MAX = 10, REF_BYTES = 25 * 1024 * 1024, REF_TOTAL = 60 * 1024 * 1024;
const BUILD = /^[a-f0-9]{16}$/, INBOX_FILE = /^[a-f0-9]{32}\.bin$/, SHA256 = /^[0-9a-f]{64}$/;
export const INBOX = '/run/procurator-web/inbox';
export const NEEDS_CORE = 'Reference files need PROCURATOR 0.59.8 or later on this server, and this one is older. Update PROCURATOR, or prepare the build without reference files.';

export const sizeText = n => n < 1024 ? `${n} bytes` : n < 1048576 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1048576).toFixed(1)} MB`;

// The plan's "references": a list (or, in front matter, a comma list) of library item ids. [] when there are none.
export function referenceIds(v) {
  if (v == null || v === '') return [];
  const list = Array.isArray(v) ? v : String(v).replace(/^\[|\]$/g, '').split(',');
  const ids = list.map(x => String(x ?? '').trim().replace(/^["']|["']$/g, '')).filter(Boolean);
  if (!ids.length) return [];
  if (ids.length > REF_MAX) throw new Error(`references: at most ${REF_MAX} files per build.`);
  const bad = ids.find(x => !REF_ID.test(x));
  if (bad !== undefined) throw new Error('references must be library item ids (lib_ and 12 hex digits, from library_recent or library_search); a file the owner just sent is in the library under its name.');
  if (new Set(ids).size !== ids.length) throw new Error('references names the same file twice.');
  return ids;
}

// A file's name as the builder will see it: no folders, no control characters, different from the names already taken.
export function safeName(name, taken = []) {
  const base = String(name ?? '').replace(/[\u0000-\u001f\u007f]/g, '').replace(/[\/\\]/g, '_').trim().replace(/^[.\s-]+/, '').slice(0, 120) || 'file';
  const used = new Set(taken.map(t => t.toLowerCase()));
  let n = base, k = 1;
  while (used.has(n.toLowerCase())) {
    k += 1;
    const dot = base.lastIndexOf('.');
    n = dot > 0 ? `${base.slice(0, dot)}-${k}${base.slice(dot)}` : `${base}-${k}`;
  }
  return n;
}

// What a review says about them (Telegram; the dashboard shows the same list from the plan).
export function referenceLines(refs) {
  if (!refs?.length) return [];
  const total = refs.reduce((a, r) => a + r.bytes, 0);
  return [`Reference files (${refs.length}, ${sizeText(total)} in all): copied to the builder for this build, where the agent reads them. This approval covers exactly these files.`,
    ...refs.map(r => `• ${r.name} (${sizeText(r.bytes)})`), ''];
}

export class ReferenceStore {
  constructor(dir, {inbox = INBOX, fsx = fs} = {}) { this.dir = path.join(dir, 'refs'); this.inbox = inbox; this.fs = fsx; }

  // ask(items, export) is the broker's library_reference on the owner socket. Returns [{id, name, bytes, sha256, data}].
  // Every inbox file the broker wrote is removed, whatever happens.
  async collect(ids, ask) {
    let got;
    try { got = await ask(ids, true); }
    catch (e) { throw new Error(/unknown library action/i.test(String(e?.message ?? e)) ? NEEDS_CORE : String(e?.message ?? e)); }
    const items = Array.isArray(got?.items) ? got.items : [];
    const out = [], names = [];
    try {
      if (items.length !== ids.length) throw new Error('The library did not answer for every reference file. Nothing was prepared.');
      let total = 0;
      for (const [i, it] of items.entries()) {
        if (it?.id !== ids[i] || !INBOX_FILE.test(it.file ?? '') || !SHA256.test(it.sha256 ?? '') || !Number.isInteger(it.bytes)) throw new Error('The library\'s answer for a reference file was not understood. Nothing was prepared.');
        const title = String(it.name ?? '').slice(0, 80) || it.id;
        if (it.bytes < 1 || it.bytes > REF_BYTES) throw new Error(`"${title}" is ${sizeText(it.bytes)}; a reference file is at most ${REF_BYTES / 1048576} MB.`);
        total += it.bytes;
        if (total > REF_TOTAL) throw new Error(`The reference files are ${sizeText(total)} in all; a build takes at most ${REF_TOTAL / 1048576} MB.`);
        const data = this.fs.readFileSync(path.join(this.inbox, it.file));
        if (data.length !== it.bytes || crypto.createHash('sha256').update(data).digest('hex') !== it.sha256) throw new Error(`"${title}" did not arrive whole from the library. Nothing was prepared; try again.`);
        const name = safeName(it.name || it.id, names);
        names.push(name);
        out.push({id: it.id, name, bytes: it.bytes, sha256: it.sha256, data});
      }
    } finally {
      for (const it of items) if (INBOX_FILE.test(it?.file ?? '')) try { this.fs.unlinkSync(path.join(this.inbox, it.file)); } catch {}
    }
    return out;
  }

  put(buildId, files) {
    if (!BUILD.test(buildId)) throw new Error('Bad build id.');
    const d = path.join(this.dir, buildId);
    this.fs.rmSync(d, {recursive: true, force: true});
    this.fs.mkdirSync(d, {recursive: true, mode: 0o700});
    files.forEach((f, n) => this.fs.writeFileSync(path.join(d, String(n)), f.data, {mode: 0o600, flag: 'wx'}));
  }

  // The files of a pending build are still exactly what its plan names (checked again before the build is queued).
  check(buildId, refs) {
    if (!BUILD.test(buildId) || !Array.isArray(refs)) return false;
    return refs.every((r, n) => {
      try {
        const p = path.join(this.dir, buildId, String(n)), st = this.fs.lstatSync(p);
        return st.isFile() && st.size === r.bytes && crypto.createHash('sha256').update(this.fs.readFileSync(p)).digest('hex') === r.sha256;
      } catch { return false; }
    });
  }

  drop(buildId) { if (BUILD.test(buildId)) this.fs.rmSync(path.join(this.dir, buildId), {recursive: true, force: true}); }

  // Files stay only while their build can still use them: keep = the ids of pending and running builds.
  sweep(keep) {
    let names = [];
    try { names = this.fs.readdirSync(this.dir); } catch { return 0; }
    let n = 0;
    for (const name of names) if (!keep.has(name)) { this.fs.rmSync(path.join(this.dir, name), {recursive: true, force: true}); n += 1; }
    return n;
  }
}
