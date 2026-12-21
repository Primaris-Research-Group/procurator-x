# LAB.md: the cart lab (X-LAB packet 07)

The lost-acknowledgement cart from the build plan's first demonstration. `lost-ack` must reproduce on the baseline and pass on
the candidate; `edit-remove` and `restart` guard the neighbors. Resolves against `catalog.json` beside this file. The amounts
illustrate configuration and authorize no spending.

```json
{
  "version": 1,
  "goal": "cart-retry",
  "template": "cart-lab-v1",
  "provider": "disposable-linux",
  "designer": "owner",
  "data": "synthetic-only",
  "network": "none",
  "cases": [
    {"id": "lost-ack", "seed": 17, "scenario": "cart.retry.v1", "grader": "persisted-once.v1", "required": true, "driver": "cart-client.v1", "expect_baseline": "fail"},
    {"id": "edit-remove", "seed": 23, "scenario": "cart.lifecycle.v1", "grader": "cart-empty.v1", "required": true, "driver": "cart-client.v1"},
    {"id": "restart", "seed": 31, "scenario": "cart.restart.v1", "grader": "persisted-once.v1", "required": true, "driver": "cart-client.v1", "expect_baseline": "fail"}
  ],
  "evidence": ["state-diff", "trace", "run-log", "cleanup-receipt"],
  "limits": {"concurrent_labs": 2, "allocation_minutes": 10, "total_usd": 5, "repair_attempts": 2, "artifact_mb": 5, "retention_days": 7},
  "clean_rounds": 2,
  "delivery": "draft-pr"
}
```
