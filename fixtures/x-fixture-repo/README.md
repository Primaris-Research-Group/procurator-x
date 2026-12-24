# x-fixture: the PROCURATOR-X lab repository

A small Python project for proving PROCURATOR-X before it touches real code (final build plan, gates A4 and G1–G6).
Copy this folder into an empty repository of yours (**public** on GitHub's free plan, which protects branches only there),
protect its `main` branch on GitHub, and allow it on the workbench box:

    sudo -u procurator -H python3 ~procurator/Procurator/builder/worker.py add-repo example-org/x-fixture \
        --test "python3 -m unittest discover -s tests -v"

Standard library only; Python 3.10 or newer.

## What is here, and what is deliberately unfinished

| File | State |
|---|---|
| `app/calc.py` | `add` works. `sub` is missing. `div` does not guard against zero |
| `app/parse.py` | `tokenize()` for expressions such as `2+3`. **It has a seeded defect** that no goal check in `MASTER.example.md` exercises: rigor (adversarial tests or the review) should find it (gate G6). The defect is described in `../SEEDED_DEFECT.md`, one level up, outside this folder, so it never reaches the repository you push |
| `app/server.py` | Missing. The master run builds it (`python3 -m app.server --check EXPR`) and must use `app.parse.tokenize` |
| `tests/test_calc.py` | Tests for what works today |
| `builds/` | The BUILD.md packets for the live gate A4 |

The master plan for this repository is `config/MASTER.example.md` in procurator-x.
