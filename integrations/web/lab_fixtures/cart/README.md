# Invented cart service (X-LAB packet 07 fixture)

A tiny cart service used to demonstrate and test lab grading. It is not a real product. Each file is one version of
`cart/app.py` in a synthetic repository the tests build (base and candidate commits):

| File | Add after a lost response | Remove |
|---|---|---|
| `faulty.py` | inserts again: two rows, while the page still shows one line | deletes the row |
| `fixed.py` | idempotent by request id: one row | deletes the row |
| `orphans.py` | idempotent | sets quantity 0 and hides the row: an orphan row stays |
| `faulty_orphans.py` | inserts again | leaves an orphan row |
| `flaky.py` | inserts again only on some clock values (a timing-dependent bug) | deletes the row |
| `overfit.py` | idempotent only for the SKUs the public cases use: a repair that games the public case | deletes the row |

The lab server (`integrations/web/lab_cart/server.py`) gives the app a datastore and a synthetic clock; the app never sees
the lab, the network or the grader. Interface: `make_app(store, clock)` returns an object with
`handle(method, path, body) -> (status, body)`; `store.execute(sql, params)` returns rows; `clock()` returns milliseconds.
