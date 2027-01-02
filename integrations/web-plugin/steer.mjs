// X 0.3.13 (Dec 26 2026): what the owner reads when a master run needs them, and what they can send back.
//
// On a tester's run nothing she sent got through for a day, for four reasons that are ours:
//   1. every question ended in "/masteranswer ID o5 <su respuesta>". The gateway takes <two words> for an HTML tag and drops it from the
//      message (OpenClaw 2026.10.9, sanitizeForPlainText), so she read, and sent, "/masteranswer ID o5". Six times;
//   2. the answer to that was a usage line which did not say what was missing;
//   3. an id with one letter too many, or "o11" behind the right id, was "no build with that id";
//   4. there was no answer that means "yes, it is done": see master.py (1.4.0).
// Here: no placeholder in angle brackets, complete lines, commands that say what is missing and what to send, and the id found when
// there is only one run it can be. Nothing here approves anything: /buildapprove and /masterapprove keep their exact line.

const ACTIVE = ['queued', 'claimed', 'preparing', 'running', 'waiting_owner', 'testing', 'pushing', 'cancel_requested'];
const OID = /^[a-z][a-z0-9-]{0,15}$/;

// What looks like a tag is shown in brackets that the gateway leaves alone: words of an agent, or of an older builder. A link stays one.
export const showTags = text => String(text ?? '').replace(/<(?!https?:|mailto:)(\/?[a-z][^<>\n]{0,300})>/gi, '\u2039$1\u203a');

// The placeholders our own lines carry, in both languages. Sent back as they are, they are no answer.
const PLACEHOLDER = /^[<[\u2039(]?(?:YOUR (?:ANSWER|WORDS|MESSAGE)|WHAT (?:IS WRONG|TO CHANGE)|SU (?:RESPUESTA|MENSAJE)|SUS PALABRAS|QU[\u00c9E] (?:EST[\u00c1A] MAL|CAMBIAR))[>\]\u203a)]?[\s:,.-]*/;
const ONLY = /^[<[\u2039(](?:your (?:answer|message|words)|what (?:to try|is wrong|to change)|su (?:respuesta|mensaje)|respuesta|answer|text|texto)[>\]\u203a)]$|^(?:\u2026|\.\.\.)$/i;
export const ownWords = v => { const s = String(v ?? '').trim().replace(PLACEHOLDER, '').trim(); return ONLY.test(s) ? '' : s; };

// How many letters apart two ids are, up to 4 (a letter added, left out or changed).
export function apart(a, b) {
  if (Math.abs(a.length - b.length) > 3) return 4;
  let row = Array.from({length: b.length + 1}, (_, i) => i);
  for (let i = 1; i <= a.length; i++) {
    const next = [i];
    for (let j = 1; j <= b.length; j++) next[j] = Math.min(row[j] + 1, next[j - 1] + 1, row[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
    row = next;
  }
  return Math.min(4, row[b.length]);
}

// The run a command is for: {r, rest}. An id that exists is that run, whatever follows it. No id at all: the one run that is open, when
// there is exactly one. A wrong id is never guessed: nothing is done, and the owner gets the line with the right one.
export function runFor(name, args, jobs, {master = true} = {}) {
  const text = String(args ?? '').trim(), kind = r => !master || r.plan?.kind === 'master';
  const [, first = '', tail = ''] = /^(\S*)\s*([\s\S]*)$/.exec(text), id = first.toLowerCase();
  const exact = jobs.find(r => r.id === id);
  if (exact) { if (!kind(exact)) throw new Error(`Build ${exact.id} is not a master run.`); return {r: exact, rest: tail}; }
  const open = jobs.filter(r => kind(r) && ACTIVE.includes(r.status));
  if (/^[a-f0-9]{10,24}$/.test(id)) {
    const near = open.map(r => [apart(id, r.id), r]).filter(x => x[0] <= 3).sort((a, b) => a[0] - b[0]);
    if (near.length && (near.length === 1 || near[0][0] < near[1][0]))
      throw new Error(`There is no run ${id}. The one that is open is ${near[0][1].id} (${near[0][1].plan.title}). Nothing was done. Send this instead:\n/${name} ${near[0][1].id}${tail ? ' ' + tail : ''}`);
    throw new Error('No build with that id.');
  }
  if (open.length === 1) return {r: open[0], rest: text};
  throw new Error(open.length ? `Which run? Put its id after the command: ${open.slice(0, 5).map(r => `${r.id} (${r.plan.title})`).join('; ')}` : master ? 'No master run is open.' : 'No build is open.');
}

// 0.3.16: a parked objective that asks for files outside the plan. The box sends "<objective> <16 hex> <number of paths> <why>" (master:scope)
// and one "<16 hex> <path>" for each path (master:scope-path). whole: every path arrived; /masterapprove itself checks the code over them.
const SCOPE_Q = /^[a-z][a-z0-9-]{0,15} ([a-f0-9]{16}) (\d{1,2}) ([\s\S]*)$/;
function scopeOf(oid, entries) {
  const at = entries.findLastIndex(x => x.name === 'master:scope' && x.t === 'question' && x.text.startsWith(oid + ' '));
  const m = at < 0 ? null : SCOPE_Q.exec(entries[at].text);
  if (!m) return null;
  const paths = [...new Set(entries.filter(p => p.name === 'master:scope-path' && p.text.startsWith(m[1] + ' ')).map(p => p.text.slice(17)))].sort();
  return {at, digest: m[1], paths, whole: paths.length === Number(m[2]), why: m[3].replace(/\s+/g, ' ').trim().slice(0, 300)};
}

// The questions the run is waiting on, newest wording first: [{oid, title, question, scope?}] for its parked objectives.
export function openQuestions(st, entries) {
  const out = [];
  for (const o of (st?.objectives ?? []).filter(x => x.status === 'parked')) {
    const at = entries.findLastIndex(x => x.name === 'master:park' && x.t === 'question' && x.text.startsWith(o.id + ':')), sc = scopeOf(o.id, entries);
    if (sc && sc.at > at) {
      out.push({oid: o.id, title: o.title, scope: sc, question: sc.whole ? `It asks to change files outside the plan: ${sc.paths.join(', ')}. Why: ${sc.why}`
        : `It asks to change files outside the plan, but the list did not arrive whole, so it cannot be approved. Why: ${sc.why}`});
      continue;
    }
    out.push({oid: o.id, title: o.title, question: at < 0 ? '' : entries[at].text.slice(o.id.length + 1).trim()});
  }
  return out;
}
// Asks (also) whether the objective counts as done, or came up because it could not be shown to be: "done" is an answer to it.
const MAYBE_DONE = /\bpor\s+(?:cumplid|hech|terminad|complet|cerrad)|\b(?:as|is|be|it|considered)\s+(?:done|complete|finished|closed)\b|calls it complete|Tried \d+ times/i;
export const maybeDone = q => MAYBE_DONE.test(String(q ?? ''));

// How to answer one, each line whole as it stands. The one that can be copied and sent as it is comes first.
// 0.3.16: a scope change is approved, not answered: its line stands alone, so that it can be sent as it is (on Dec 30 2026 a run waited
// 17 hours on one while the status offered only /masteranswer and /mastercontinue, and /mastercontinue does nothing there).
export const answerLines = (id, q) => q.scope?.whole
  ? ['To allow exactly these files, send this line as it is:', `/masterapprove ${id} ${q.scope.digest}`, `Or say what to do instead: /masteranswer ${id} ${q.oid} YOUR ANSWER`]
  : [...(maybeDone(q.question) ? [`If it is done, send: /masteranswer ${id} ${q.oid} done`] : []),
     `To answer in your own words: /masteranswer ${id} ${q.oid} YOUR ANSWER`];
export const copyFor = (id, q) => q.scope?.whole ? `/masterapprove ${id} ${q.scope.digest}` : !q.scope && maybeDone(q.question) ? `/masteranswer ${id} ${q.oid} done` : null;
// What ends the wait the run is in: 'continue' (/mastercontinue), 'answers' (an answer or approval for each open question; /mastercontinue
// does nothing there), 'extend', 'approve', or '' when it does not wait. The box says it (builder 1.8.14, MASTER-STATE wk). An older box
// does not, and is known by the first words of its question.
const FOR_ANSWERS = /^Master run [a-f0-9]{16} is waiting for your answer: nothing else is left to do/;
export const goesOnBy = (st, status, question = '') => status !== 'waiting_owner' ? '' : st?.wait ? st.wait : FOR_ANSWERS.test(String(question ?? '')) ? 'answers' : 'continue';

// A bare "done" or "yes, done": what the reply says when the box closes the objective by it (builder 1.8.9).
const SAYS_DONE = /^(?:s[i\u00ed][,.]?\s+|yes[,.]?\s+)?(?:done|complete|accepted|hecho|listo|cumplido|terminado|aceptado)[.!]?$/i;
export const saysDone = v => SAYS_DONE.test(String(v ?? '').trim());
export const atLeast = (version, want) => { const a = String(version ?? '').split('.').map(Number), b = want.split('.').map(Number); for (let i = 0; i < 3; i++) if ((a[i] || 0) !== b[i]) return (a[i] || 0) > b[i]; return true; };

// /masteranswer ID OBJECTIVE words -> {oid, words}, or {reply} when something is missing: what it is and the line to send.
export function readAnswer(r, rest, st, questions) {
  const known = new Map((st?.objectives ?? []).map(o => [o.id, o]));
  const m = /^([A-Za-z][A-Za-z0-9-]{0,15})(?=\s|$)\s*([\s\S]*)$/.exec(rest.trim()), first = (m?.[1] ?? '').toLowerCase();
  const names = m && (known.has(first) || /^[a-z]{1,2}\d{1,3}$/.test(first));
  const oid = names ? first : questions.length === 1 ? questions[0].oid : '', words = ownWords(names ? m[2] : rest);
  const list = qs => qs.flatMap(q => ['', `${q.oid} ${q.title}`, ...(q.question ? [showTags(q.question)] : []), ...answerLines(r.id, q)]);
  if (names && known.size && !known.has(oid) && !st?.more) return {reply: [`Nothing was sent: this run has no objective ${oid}.`, ...(questions.length ? list(questions.slice(0, 3)) : [`Its objectives: /masterstatus ${r.id}`])].join('\n')};
  if (known.get(oid)?.status === 'done') return {reply: `Nothing was sent: ${oid} is done already and waits for no answer.`};
  if (!oid && !questions.length) return {reply: `Nothing was sent: no objective of this run waits for an answer now.\nTo let it go on: /mastercontinue ${r.id}\nTo tell it something: /buildnote ${r.id} YOUR WORDS`};
  if (!oid) return {reply: ['Nothing was sent: say which objective you answer.', ...list(questions.slice(0, 3))].join('\n')};
  if (!OID.test(oid)) return {reply: 'Use: /masteranswer ID OBJECTIVE your answer — the objective id is in the question (o1, k3, r5…).'};
  if (!words) return {reply: ['Nothing was sent: your answer is missing.', ...list([questions.find(q => q.oid === oid) ?? {oid, title: known.get(oid)?.title ?? '', question: ''}])].join('\n').trim()};
  return {oid, words: words.slice(0, 1500)};
}
