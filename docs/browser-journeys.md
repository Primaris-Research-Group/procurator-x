# Browser journeys and controlled recovery experiments (X-LAB packet 16)

`integrations/web/browser_journey.py` drives a pinned browser through the fictional cart's page (`integrations/web/lab_cart/web.py`) inside one allocated fixture. It grades what the store persisted, outside the app, and keeps sanitized evidence with an expiry.

## The disposable application

`lab_cart/web.py` serves the packet 07 cart (`server.py`, the same app modules under `cart/app.py`) as a small page on 127.0.0.1. The page adds one item, updates a line's quantity, and removes a line. It retries an unanswered request with the same request id, and disables its Add button while an add is in flight. It sends a heartbeat every 100 ms.

Request ids come from a seeded generator in the page, and the lab's clock moves only with requests, so a run is repeatable.

**Faults** come from the allocation's plan, never from a request. They are accepted only inside an active fixture allocation whose scratch directory holds the run.

| Fault | Effect |
|---|---|
| `delay_ms` | Hold a response; the synthetic clock moves by the same amount |
| `lose` | Commit the nth request, then drop the connection before answering |
| `restart_after_lost` | Start a new app worker on the same store after each lost confirmation |
| `duplicate` | The network delivers the nth request to the app twice |
| `heavy_page` | The first page loads block the renderer, while loading or `after_ms` after the cart first shows |

## A journey

The journeys are `cart.lifecycle.browser.v1` (add, update to two, remove), `cart.lost-ack.browser.v1`, `cart.double-submit.browser.v1`, `cart.slow.browser.v1` and `cart.heavy-page.browser.v1`.

A run goes like this:
1. **Pin first.** The browser must be the plan's pinned version, checked before anything is allocated. The browser's own background traffic is turned off.
2. **Run.** The steps run in a fresh allocation, at one viewport. Every journey ends with a settle check: the page must keep sending heartbeats.
3. **Grade outside the app.** After the server stops, the store and the lab's trace are graded by `lab_grade` (`cart-empty.v1` or `persisted-once.v1`). The event log is checked for request ids that took effect twice.
4. **Keep the evidence.** It lands in `<evidence>/<run>/`: `trace.jsonl` (the lab's), `browser.jsonl` (sanitized: step timings and request method, path, status and failure; no headers, cookies, bodies or query strings; secret-shaped text masked), `state.json`, `screenshot.png` and `teardown.json`. After a stuck renderer it also holds `resources.json` and `recovery.json`. Everything is listed in `manifest.json` with its digest and an expiry (the plan's retention). A failed run also keeps what it saw.
5. **Tear down.** Teardown stops the server, closes the browser, removes the scratch directory (store, trace, profile) and writes a receipt. `sweep_evidence` removes runs past their expiry.

## The cleanup receipt

`teardown.json` is part of the result. `verify()` takes no run without it.

- **What it says.** Its run, its allocation, and three answers, each on its own: the browser closed, the server stopped, the scratch directory is gone. Anything but a plain yes to each (no, not known, missing) blocks.
- **Whose it is.** It must be listed in the manifest, be the file `teardown.json` in the run's own folder (no path, no link), match its digest and size, be unexpired, and name this run and this allocation. Another run's receipt in its place is refused.
- **Written whatever happened.** A driver, a grader or a copy that raises still ends with every cleanup step tried and recorded; the failure that came first is the one raised. Cleanup steps that fail are each recorded as "no".
- **What could not be removed stays visible.** `Allocations.leftovers()` lists it with its allocation and run (state `teardown_failed`).
- **The manifest is written last, in one move.** A run never looks finished before its cleanup is on record. After a lost process, `reconcile(allocs, evidence)` tears down what is left and closes the run as `interrupted`: its receipt says nobody saw the browser and the server stop, so it can never verify.

## Stuck renderers

A watchdog thread never touches the browser driver. It reads the heartbeats the server receives, and the renderer processes from `/proc`.

1. When a step brings no heartbeat for `stuck_after_ms`, the watchdog samples renderer CPU and memory and ends the busiest renderer.
2. The journey opens a new page. That page must show the cart and send `ALIVE_BEATS` heartbeats within `deadline_ms`, or the recovery has failed and the run ends with its evidence.

In testing, a page busy for 20 s was detected after about 1 s and back about 0.2 s later, against a 2.5 s deadline.

## Verification

`verify(manifests, evidence_root)` returns VERIFIED only when all of these hold:
- the journey ran on two fresh allocations at two viewports;
- every required artifact (plus resources and recovery after a stuck renderer) is present, unexpired and matches its digest;
- every grade passed, with no duplicate effect;
- the runs agree on the outcome.

A missing, changed or expired artifact, or too few runs, makes it BLOCKED. A failed grade or a duplicate effect makes it NEEDS_CHANGES.

## Not wired yet

- **Lab service:** journeys are not run through `lab_service` (packet 06) on pool machines. Allocations here come from `browser_journey.Allocations`, which mirrors their record.
- **Lab image:** the lab image does not ship Playwright and a pinned Chrome yet. The tests skip the browser cases where either is missing.
