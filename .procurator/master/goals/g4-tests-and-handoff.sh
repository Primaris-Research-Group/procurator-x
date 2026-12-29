set -eu
export PROCURATOR_NO_KEYS=1
unset PYTHONOPTIMIZE
python3 -B - <<'PY'
from pathlib import Path
import unittest
p=Path("docs/xlab-demo.md")
assert p.is_file() and Path("tests/test_xlab_demo.py").is_file()
doc=p.read_text().lower()
assert all(x in doc for x in ['synthetic','tools/xlab_demo.py','--digest','--fixture','restart','twice','overfit'])
suite=unittest.defaultTestLoader.discover('tests',pattern='test_xlab_demo.py')
r=unittest.TextTestRunner().run(suite)
assert r.wasSuccessful() and r.testsRun>=5 and not r.skipped
PY
