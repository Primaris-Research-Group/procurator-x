---
repo: example-org/x-fixture
base: main
agent: claude
model: sonnet
builder: workbench
paths: [app/, tests/]
max_minutes: 20
---
# Add calc.mul

## Goal
Add `mul(a, b)` to app/calc.py, returning a times b, in the style of `add`.

## Acceptance
- [ ] `calc.mul(4, 5) == 20` and `calc.mul(-2, 3) == -6`
- [ ] a unit test in tests/test_calc.py covers it
- [ ] the existing tests still pass

## Do not touch
- .github/, LICENSE

## Notes
Live gate A4, build 1 of 4: this one should pass and open a draft pull request.
