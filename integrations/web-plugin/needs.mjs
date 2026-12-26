// What a plan needs from the builder's machine (X 0.3.12, Dec 26 2026).
// A master run learned at 6 AM, five hours after its approval, that one of its frozen checks needed a browser the workbench did not have.
// Now a plan says what it needs ("needs: browser" in its front matter, or the tool's needs), a check that names a browser counts as
// saying so, and the plan is not prepared for a machine that has none: the owner reads the one command that turns it on instead.
//   * a builder says what it can do in its check-in (worker 1.8.7: features, {name: short text}); PROCURATOR 0.59.8 keeps it, and gives
//     a build only to a builder that has what the plan needs;
//   * needs: none says a check only mentions a browser and does not open one.
// The next ability (OCR, .NET, a phone) is one more entry in WHAT.
const NAME = /^[a-z][a-z0-9-]{0,23}$/;
export const TURN_ON = 'sudo bash install-procurator-builder-server.sh --browser on';
const WHAT = {
  browser: {a: 'a browser', since: '1.8.7', how: `On the workbench, once: ${TURN_ON} (the installer the workbench was set up with, of PROCURATOR-X 0.3.12 or later).`,
    // The same words as the builder's NEEDS_BROWSER (worker.py).
    words: /\b(?:PROCURATOR_TEST_CHROME|PROCURATOR_PLAYWRIGHT_PATH|CHROME_BIN|PUPPETEER_EXECUTABLE_PATH|playwright|puppeteer|chromium|selenium|webdriver|chromedriver|google-chrome)\b/i},
};
export const NEEDS = 'Optional: what the plan needs from the builder\'s machine. ["browser"] when a check or test opens a page in a real browser (Playwright, Puppeteer, Chrome); build_status shows which builder has one. ["none"] when a check only mentions a browser. Left out: a check that names a browser counts as needing one.';

// What a builder's check-in says it can do: {name: text}, or null when it (or this server) is too old to say.
export function featuresOf(v) {
  if (!v || typeof v !== 'object' || Array.isArray(v)) return null;
  return Object.fromEntries(Object.entries(v).slice(0, 20).filter(([k, t]) => NAME.test(k) && typeof t === 'string')
    .map(([k, t]) => [k, t.replace(/[\u0000-\u001f\u007f\u200b-\u200f\u2028\u2029\ufeff]/g, '').trim().slice(0, 80)]));
}

// The plan's own words: null when it does not say, [] for "none", else the names.
export function needsSaid(v) {
  if (v === undefined || v === null || v === '') return null;
  const list = (Array.isArray(v) ? v : String(v).replace(/^\[|\]$/g, '').split(',')).map(x => String(x ?? '').trim().replace(/^["']|["']$/g, '').toLowerCase()).filter(Boolean);
  if (!list.length || (list.length === 1 && ['none', 'nothing', 'no'].includes(list[0]))) return [];
  const bad = list.find(x => !WHAT[x]);
  if (bad !== undefined) throw new Error(`needs: "${bad.slice(0, 40)}" is not something a builder can be asked for. Use: ${Object.keys(WHAT).join(', ')}, or none.`);
  return [...new Set(list)];
}
export const needsFound = texts => Object.keys(WHAT).filter(k => (texts ?? []).some(t => WHAT[k].words.test(String(t ?? ''))));

const version = v => { const m = /^(\d+)\.(\d+)\.(\d+)/.exec(v ?? ''); return m ? Number(m[1]) * 1e6 + Number(m[2]) * 1e3 + Number(m[3]) : 0; };
const has = (b, k) => !!b.features && Object.hasOwn(b.features, k);
// The builders that have everything the plan needs, those first; all of them when none has.
export const fittest = (needs, list) => { const l = list.filter(b => needs.every(k => has(b, k))); return l.length ? l : list; };

// said: needsSaid(); found: needsFound(). Returns what the plan carries (undefined: nothing to say), or throws with what to do.
// A need the plan states is held to. One that is only read from a check's words is held to on a workbench that says what it can do;
// on a PC or a Mac, or a builder too old to say, the plan goes on as before and the review mentions it (needsNote).
export function settleNeeds(said, found, eligible) {
  if (said && !said.length) return [];
  const needs = said ?? found;
  if (!needs.length) return undefined;
  if (eligible.some(b => needs.every(k => has(b, k)))) return needs;
  if (!said && eligible.some(b => b.contract < 3 || !b.features)) return undefined;
  const k = needs.find(n => !eligible.some(b => has(b, n))) ?? needs[0], w = WHAT[k], names = eligible.map(b => b.label).join(' and ') || 'the builder';
  if (eligible.some(b => !b.features && version(b.version) >= version(w.since)))
    throw new Error(`This plan needs ${w.a}. ${names} may have one, but this server is too old to know: that takes PROCURATOR 0.59.8 or later. Update PROCURATOR, then prepare the plan again.`);
  if (eligible.length && eligible.every(b => version(b.version) < version(w.since)))
    throw new Error(`This plan needs ${w.a}, which a builder can have from ${w.since}; ${names} ${eligible.length > 1 ? 'are' : 'is'} older. The owner updates the builder first (the manual: /manual xsetup). ${w.how}`);
  throw new Error(`This plan needs ${w.a}, and ${names} ${eligible.length > 1 ? 'have' : 'has'} none. Nothing was prepared. ${w.how} Then prepare it again.` +
    (said ? '' : ' The plan names one; if no check opens a page in it, say needs: none.'));
}

// What the review says about it, under "Runs on".
export function needsLines(plan, texts, eligible) {
  const line = k => { const b = eligible.find(x => has(x, k)); return `Needs: ${WHAT[k].a}. ` + (b ? `${b.label} has ${b.features[k] || 'one'}.` : 'No builder that allows this repository has one now; it waits until one does.'); };
  if (plan.needs) return plan.needs.filter(k => WHAT[k]).map(line);
  return needsFound(texts).map(k => `Note: the plan names ${WHAT[k].a}, and ${eligible.map(b => b.label).join(' and ') || 'the builder'} has not said whether it has one.`);
}
export const needsWords = k => WHAT[k]?.a ?? k;
