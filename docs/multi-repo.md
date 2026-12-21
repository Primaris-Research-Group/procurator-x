# Multi-repository changes and linked draft PRs (X-LAB packet 11)

`integrations/web/multirepo.py` (standard library) handles a change that spans repositories, starting with an API and its
consumer. Nothing in it merges, and nothing from a repository is executed: git reads files, and the checks are declarative.

## The plan

Per repository:

| Field | What it holds |
|---|---|
| `remote` | owner/name |
| `base` | the base branch |
| `pin` | the base commit everything is verified against (40 hex) |
| `paths` | the path scope a change may touch |
| `provides` | contract id: artifact path, e.g. `cart-api@1: api/contract.json` |
| `consumes` | contract id: `{check, expects}`, e.g. `fields-subset` against `web/expects.json` |
| `tasks` | the work items that need this repository |

`check_plan` refuses:
- a contract nobody provides, or one provided twice;
- a repository consuming its own contract;
- a missing pin or path scope;
- a cycle between repositories.

`merge_order` puts producers before consumers.

## The integration manifest

`build_manifest(plan, candidates, gits, suites)` records, for each repository:
- its candidate commit, which must descend from the pin;
- the files it changed, which must be inside the path scope;
- its artifacts and their digests;
- its own suite result.

For each contract, it records the consumer check run against the **exact** producer artifact and consumer commit. Then it gives the merge order and a verdict:
- **NEEDS_CHANGES:** a suite fails, a change leaves its path scope, or a consumer is incompatible;
- **BLOCKED:** no candidate, not on the pin, or no artifact;
- **VERIFIED:** none of the above.

An incompatible consumer blocks verification even when every repository's own suite passes. For example, the API renames `request_id` and the consumer still uses it.

`check_current(manifest, heads, base_heads)` decides whether the evidence is still current:
- A candidate that moved makes its own evidence stale, along with every contract check that used it.
- A base that moved past its pin must be re-pinned, re-verified and approved again.

A stale manifest is not published.

## Publishing

`Publisher(host, token, ops_path)` publishes a verified, current manifest as linked **draft** PRs in merge order.

**Distinct operations.** Each repository's PR is its own operation in an operation log. When every PR exists, each PR's links are a further operation. A retry repeats only what did not succeed. A PR that the host created before failing is found by its branch and adopted, not opened again.

**PR bodies** carry:
- the manifest digest;
- the merge order with each PR's link;
- a rollback plan in reverse order;
- the contract check results.

**One credential.** A repository the token cannot reach is **blocked**:
- its PR is not attempted;
- `block_tasks` parks its work items in the project store, while the other repositories' tasks go on;
- the publisher never asks for another or broader credential.

**No automatic merge.** The publisher has no merge operation.

**Delivery report.** `delivery` lists what was published, what remains (each step, why, and how to retry it) and a reversal plan: close the published PRs and delete their branches, in reverse order. Nothing was merged.

**Single-PR mode.** A plan with one repository publishes one draft PR, with no linking step.

## Outstanding

- **The Git host is mocked in the tests.** A real host adapter (GitHub, through the box's existing `gh` credential and the same five operations: `push`, `find_pr`, `create_pr`, `update_pr` and `can_access`) is not written yet.
- **Not wired into master runs.** Master runs still deliver a single PR as before.
