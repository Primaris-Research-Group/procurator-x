# LAB.md: an example lab plan (version 1)

Copy this beside a goal's MASTER.md to describe the lab its checks run in. The JSON block is the whole plan. The controller
reads nothing else, runs nothing written here, and refuses the file if it holds any other fenced block.

- Every name (template, provider, designer, scenario, grader, driver, held-out suite, evidence kind) must be in the controller's
  approved catalog. The controller pins each one to a digest. The owner approves that digest, and a changed seed, threshold,
  image or grader is a new plan that needs a new approval.
- `data` is always `synthetic-only`, `network` is `fixture-only` or `none`, and `delivery` is always `draft-pr`.
- A required case cannot be disabled. `expect_baseline: "fail"` says the baseline must reproduce the failure before a fix counts.
- The amounts below illustrate configuration. They authorize no spending.

This example resolves against the synthetic catalog in `integrations/web/lab_fixtures/catalog.json`. None of the images, graders
or drivers it names exist yet; see `docs/lab-plans.md`.

~~~json
{
  "version": 1,
  "goal": "cart-retry",
  "template": "synthetic-store-v1",
  "provider": "disposable-linux",
  "designer": "gemini-4-carbon",
  "data": "synthetic-only",
  "network": "fixture-only",
  "cases": [
    {"id":"lost-ack","seed":17,"scenario":"cart.retry.v1","grader":"persisted-once.v1","required":true,"driver":"cart-client.v1","expect_baseline":"fail"},
    {"id":"edit-remove","seed":23,"scenario":"cart.lifecycle.v1","grader":"cart-empty.v1","required":true},
    {"id":"restart","seed":150,"scenario":"cart.restart.v1","grader":"persisted-once.v1","required":false,"enabled":false}
  ],
  "holdout_suite": "cart-private-v1",
  "evidence": ["state-diff","trace","run-log","cleanup-receipt"],
  "limits": {"concurrent_labs":2,"allocation_minutes":20,"total_usd":20,"repair_attempts":2,"artifact_mb":50,"retention_days":7},
  "clean_rounds": 2,
  "delivery": "draft-pr"
}
~~~

Text outside the block, like this, is for people only.
