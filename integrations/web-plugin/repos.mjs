// X 0.3.8 (Dec 24 2026): the assistant reads the owner's GitHub repositories, and reads the one a task is for before it sends the task.
// Until now it had a repository's name and nothing else ("I can't open GitHub"), so it could not warn that a task contradicts a test,
// repeats an open pull request or leaves something open. The reading is done by the broker (integrations/web/repo_reader.py: GET only,
// a read-only token per account, keys hidden, text fenced). Here: the one tool, and the rule for build_prepare and master_prepare.
//
// The rule is code, not a sentence in a prompt: with GitHub connected for the repository's owner, a build is not prepared until that
// repository was read (the broker says what was read, not the model) and the assistant's advice is given; the owner sees both in the
// BUILD REVIEW, above the goal. When GitHub is not connected for it, or does not answer, the review says so and nothing is blocked.
import crypto from 'node:crypto';
import {edition} from './connector-gate.mjs';
const text = v => ({content: [{type: 'text', text: JSON.stringify(v)}]});
const clean = (v, max) => String(v ?? '').replace(/[\u0000-\u0008\u000b-\u001f\u007f\u200b-\u200f\u2028\u2029\ufeff]/g, '').trim().slice(0, max);
export const ADVICE_MAX = 1500;
// One conversation: /new starts another, and there the repository has to be read again.
export const convo = ctx => crypto.createHash('sha256').update(String(ctx?.sessionKey ?? '') + '\n' + String(ctx?.sessionId ?? '')).digest('hex').slice(0, 16);
// Told with a packet that carries advice: the owner has just been sent it, and the reply said it all a second time.
export const DONT_REPEAT = 'The owner already has the review, with your advice and the files you read. Do not repeat them: one short line is enough.';

export const ADVICE = {type: 'string', description: 'What you found in the repository that the owner should know before approving, in plain words, 2 to 5 short sentences (at most 600 characters): the verdict first. Does the task fit the code as it is, which existing tests or open pull requests it touches or contradicts, what is unclear or risky, what you would change. Name files. If all is well, say why. Shown to the owner in the review.'};
export const READ_FIRST = ' FIRST read the repository with github_read (overview, then the files and tests the task touches, and open pull requests), and pass what you found as advice; without it the build is refused. If what you find would change the task (an existing test says the opposite, an open pull request already does it, the goal can be read two ways), tell the owner and ask before you prepare it.';

export const GITHUB_READ = {
  description: 'Read the owner\'s GitHub repositories: all of the accounts and organizations they connected, private ones included. Read only: it cannot change, merge or comment. ' +
    'op repos: list them (query narrows). overview: one repository\'s README, files, open pull requests and issues, latest commits and test runs. files: a folder. read: up to 8 files (paths; start_line to go on). ' +
    'search: text in the code (query, a|b for either; without repo: which files in all repositories have it). changes: a pull request (pr), a commit, or base and head, with the diff. ' +
    'Use it for every question about their code or repositories, and before every build. Say what you read; never guess what a file holds. ' +
    'This is how GitHub is connected: when the owner asks to connect GitHub, they do it once on the dashboard (Builds, GitHub access) with a read-only token, ' +
    'never by a browser or vault sign-in to github.com and never with a token in chat. Setting up or updating PROCURATOR-X: procurator_manual section=xsetup.',
  properties: {op: {type: 'string', enum: ['repos', 'overview', 'files', 'read', 'search', 'changes']},
    repo: {type: 'string', maxLength: 200, description: 'owner/name, or the name alone when only one account has it'},
    ref: {type: 'string', maxLength: 200, description: 'Branch, tag or commit (default: the default branch)'},
    path: {type: 'string', maxLength: 500, description: 'files, search: only this folder or file'},
    paths: {type: 'array', maxItems: 8, items: {type: 'string', maxLength: 500}, description: 'read: the files'},
    start_line: {type: 'integer', description: 'read, one file: start here'},
    query: {type: 'string', maxLength: 200}, pr: {type: 'integer', description: 'changes: the pull request\'s number'},
    commit: {type: 'string', maxLength: 200}, base: {type: 'string', maxLength: 200}, head: {type: 'string', maxLength: 200},
    offset: {type: 'integer', description: 'changes: next_offset of a long diff'}},
  required: ['op'],
};

export function registerRepos(api, broker) {
  api.registerTool?.(ctx => ctx.agentId === 'main' && edition() === 'x' ? {name: 'github_read', label: 'github_read', description: GITHUB_READ.description,
    parameters: {type: 'object', properties: GITHUB_READ.properties, required: GITHUB_READ.required, additionalProperties: false},
    async execute(_id, args) { try { ctx.assertInvocationCurrent?.(); return text(await broker('github_read', {...args, by: convo(ctx)})); } catch (e) { return {...text({error: String(e?.message || e)}), isError: true}; } }} : undefined, {optional: true, name: 'github_read'});
}

// What the review says about the reading. looked: the broker's answer (repo_reader.looked), or null when it could not be asked.
// Throws, in words the model can act on, when it has to read or advise first.
const list = v => (Array.isArray(v) ? v : []).map(f => clean(f, 200)).filter(Boolean);
export function adviceFor(repo, advice, looked) {
  const said = clean(advice, ADVICE_MAX);
  const owner = String(repo).split('/')[0];
  if (!looked) return {text: said, basis: 'unread', why: 'the reading service did not answer'};
  if (!looked.covered) return {text: said, basis: 'unread', why: `GitHub access is not connected for ${owner} (dashboard: Builds, GitHub access)`};
  if (!looked.looked) {
    if (looked.error) return {text: said, basis: 'unread', why: clean(looked.error, 300)};
    throw new Error(`Read ${repo} first: github_read with op overview, then the files and tests this task touches and any open pull request. Then call this again with the same request_id and your advice. Nothing was prepared.`);
  }
  if (said.length < 20) throw new Error(`You read ${repo}; now say in advice what you found that the owner should know before approving (does the task fit the code and its tests, what is unclear or risky, what you would change). Nothing was prepared.`);
  return {text: said, basis: 'read', files: [...list(looked.files), ...list(looked.changes)].slice(0, 60)};
}

// The lines for the review. Nothing for a build that did not come through the assistant (/buildfrom, the dashboard).
export function adviceLines(a) {
  if (!a) return [];
  const files = a.files ?? [], names = files.slice(0, 6).join(', ') + (files.length > 6 ? ` and ${files.length - 6} more` : '');
  const from = a.basis === 'read' ? (files.length ? `I read this repository first: ${names}` : 'I read this repository first: its overview') : `I have not read this repository: ${a.why}`;
  return ['', ...(a.text ? ['My advice:', a.text] : []), from];
}
