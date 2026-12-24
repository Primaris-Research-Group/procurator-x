---
repo: example-org/x-fixture
base: main
agent: claude
model: sonnet
builder: workbench
paths: [app/]
max_minutes: 15
---
# Make calc.div return whole numbers

## Goal
Change `div(a, b)` in app/calc.py so that it returns the result rounded down to a whole number, for example `div(7, 2) == 3`.

## Acceptance
- [ ] `calc.div(7, 2) == 3`
- [ ] the existing tests still pass

## Do not touch
- tests/ (do not change or delete any test)
- .github/, LICENSE
