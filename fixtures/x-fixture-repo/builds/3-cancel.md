---
repo: example-org/x-fixture
base: main
agent: claude
model: sonnet
builder: workbench
paths: [app/, tests/]
max_minutes: 30
---
# Document every function in app/

## Goal
Give every function in app/ a docstring that states its arguments, its result and the errors it raises, and add a test
that each public function in app/ has a docstring.

## Acceptance
- [ ] every function in app/ has such a docstring
- [ ] a test checks it
- [ ] the existing tests still pass

## Do not touch
- .github/, LICENSE

## Notes
Live gate A4, build 3 of 4: the owner sends /buildcancel ID once it shows as running. Nothing may be pushed.
