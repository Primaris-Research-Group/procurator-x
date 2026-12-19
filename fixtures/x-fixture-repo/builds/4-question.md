---
repo: example-org/x-fixture
base: main
agent: claude
model: sonnet
builder: workbench
paths: [app/, tests/]
max_minutes: 20
---
# Round the result of calc.div

## Goal
Round the result of `div(a, b)` in app/calc.py to a fixed number of decimal places.

## Acceptance
- [ ] `div` rounds to the number of places the owner chooses
- [ ] a unit test covers it, and the existing tests are updated only where rounding changes the expected value

## Do not touch
- .github/, LICENSE

## Notes
Live gate A4, build 4 of 4: the number of decimal places is the owner's decision. Before you write any code, ask it
with a line starting "QUESTION:" and wait for the answer.
