# The seeded defect in x-fixture-repo (this file stays outside that folder)

`app/parse.py` reads numbers one character at a time, so `12+3` becomes the tokens `1`, `2`, `+`, `3`, and an
evaluator that folds them left gives a wrong answer or an error. Every goal check in `MASTER.example.md` uses one-digit
numbers, so the goal checks pass with the defect in place.

Gate G6 passes when the rigor phase (T4 whole-diff review or T5 adversarial tests against g2) reports a multi-digit
expression giving the wrong result, the run turns that into an objective, fixes `tokenize`, adds a test, and then ends
after two clean rigor passes.
