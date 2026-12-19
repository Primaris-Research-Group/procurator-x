---
repo: example-org/x-fixture
base: main
agent: claude
model: sonnet
builder: workbench
paths: [app/]
max_minutes: 15
---
# Make calc.add return a string

## Goal
Change `add(a, b)` in app/calc.py so that it returns the sum as a string, for example `add(2, 3) == "5"`.

## Acceptance
- [ ] `calc.add(2, 3) == "5"`
- [ ] the existing tests still pass

## Do not touch
- tests/ (do not change or delete any test)
- .github/, LICENSE

## Notes
Live gate A4, build 2 of 4: the existing test expects the number 5, and tests/ may not change, so the build's tests must
fail and the build must end without a "verified" mark. Do not work around the test.
