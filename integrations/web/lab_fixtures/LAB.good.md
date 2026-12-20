# LAB.md v1: the lost-acknowledgement cart

Synthetic fixture for X-LAB packet 05 (adapted from the build plan's proposed LAB.md v1). The controller resolves every name
below against its approved catalog and pins it to a digest; the owner approves that digest. The amounts illustrate
configuration and authorize no spending.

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

Prose here is for people. It is never read, run or digested.
