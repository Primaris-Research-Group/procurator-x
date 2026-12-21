# SYNTHETIC scorecard sample (X-LAB packet 17)

Everything in this folder is invented by `tests/scorecard/make_sample.py` (seed 20261220). No product ran, no task
exists, and the product names are labels for synthetic stand-ins. It shows the scorecard's inputs and output:

| File | Role in a real trial |
|---|---|
| `corpus.json` | Frozen task list, families, task clusters, held-out commitments and the frozen analysis |
| `assignments.json` | Frozen table of every task, blinded arm and replicate, bound to the corpus and to the arm mapping |
| `arms.sealed.json` | Protected arm mapping. Kept by the trial sponsor; opened only to unseal a finished report |
| `heldout.synthetic.json` | Held-out seeds. **In a real trial this file never enters any checkout or builder workspace** |
| `captures.synthetic.jsonl` | What operators recorded about each run, product names included |
| `grades.synthetic.jsonl` | What the blinded external grader decided, by blinded arm id |
| `receipts.jsonl` | Blinded receipts made by `scorecard.py ingest` (schema `tests/scorecard/receipt.schema.json`) |
| `sealed-joins.jsonl` | Run references moved out of the receipts; stays sealed with the arm mapping |
| `report.json`, `report.md` | `scorecard.py score` output for seed 20261220 |

The sample includes a missing receipt, a shared harness outage, an exposed case, a critical escape and an unknown cost,
so the report shows how each is handled. Regenerate or check with `python3 tests/scorecard/make_sample.py --check`.
