---
repo: example-org/x-fixture
base: main
builder: workbench
model: sonnet
---
# Fixture: a correct calculator and its HTTP endpoint

## Goals
- g1: `calc.add`, `calc.sub` and `calc.div` return the right results, and dividing by zero raises a ValueError with the message "division by zero".
- g2: `python3 -m app.server --check 2+3` prints `5` and exits 0; a malformed expression prints an error and exits 2.

## Checks
### g1 01-arithmetic
```sh
python3 -c "from app import calc; assert calc.add(2, 3) == 5 and calc.sub(2, 3) == -1 and calc.div(7, 2) == 3.5"
```
### g1 02-zero
```sh
python3 - <<'PY'
from app import calc
try:
    calc.div(1, 0)
except ValueError as e:
    assert str(e) == 'division by zero', e
else:
    raise SystemExit('no ValueError')
PY
```
### g2 01-cli
```sh
out=$(python3 -m app.server --check 2+3) && [ "$out" = "5" ]
```
### g2 02-bad-input
```sh
python3 -m app.server --check '2+' >/dev/null 2>&1; [ $? -eq 2 ]
```

## Scope
- may change: app/, tests/
- never change: .github/, LICENSE

## Rigor
- clean passes: 2
- reruns: 3
- coverage: off
- mutation: off
- adversarial: on
- reviewer: api

## Limits
- share: 50%
- window: 5h
- quiet: off
- timezone: America/New_York
- cycles: 60
- days: 3
- attempts: 3
- stall: 5
- cycle minutes: 20

## Ask
Decide implementation details yourself. Ask before adding any dependency outside the Python standard library.
