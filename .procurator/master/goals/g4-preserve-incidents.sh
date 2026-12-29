set -eu
export PROCURATOR_NO_KEYS=1
unset PYTHONOPTIMIZE
python3 -B - <<'PY'
import sys,unittest
sys.path.insert(0,'integrations/web')
names=['test_lab_grading.LostResponse','test_lab_incidents.Repairs','test_lab_incidents.Box.test_a_master_run_round_trip']
suite=unittest.defaultTestLoader.loadTestsFromNames(names)
r=unittest.TextTestRunner().run(suite)
assert r.wasSuccessful() and r.testsRun>=9 and not r.skipped
PY
