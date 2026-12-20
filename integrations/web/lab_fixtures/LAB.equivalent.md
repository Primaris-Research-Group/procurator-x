# Same plan, written differently

Different prose, a different fence, keys and cases in another order, and the defaults written out. It must normalize to the
same digest as LAB.good.md.

```json
{
  "delivery": "draft-pr",
  "clean_rounds": 2,
  "limits": {"retention_days": 7, "artifact_mb": 50, "repair_attempts": 2, "total_usd": 20.0, "allocation_minutes": 20, "concurrent_labs": 2},
  "evidence": ["cleanup-receipt", "run-log", "trace", "state-diff"],
  "holdout_suite": "cart-private-v1",
  "cases": [
    {"id": "restart", "seed": 150, "scenario": "cart.restart.v1", "grader": "persisted-once.v1", "required": false, "enabled": false},
    {"required": true, "grader": "cart-empty.v1", "scenario": "cart.lifecycle.v1", "seed": 23, "id": "edit-remove",
     "enabled": true, "expect_baseline": "any", "predicates": ["no_orphan_rows", "cart_empty"], "thresholds": {}},
    {"id": "lost-ack", "seed": 17, "scenario": "cart.retry.v1", "grader": "persisted-once.v1", "required": true, "driver": "cart-client.v1",
     "expect_baseline": "fail", "predicates": ["one_mutation", "one_item"], "thresholds": {"max_mutations": 1}}
  ],
  "network": "fixture-only",
  "data": "synthetic-only",
  "designer": "gemini-4-carbon",
  "provider": "disposable-linux",
  "template": "synthetic-store-v1",
  "goal": "cart-retry",
  "version": 1
}
```
