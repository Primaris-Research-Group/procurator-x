set -eu
export PROCURATOR_NO_KEYS=1
unset PYTHONOPTIMIZE
python3 -B - <<'PY'
import hashlib,json,sqlite3,subprocess,sys,tempfile
from pathlib import Path
cli=Path("tools/xlab_demo.py")
assert cli.is_file(), "Implement tools/xlab_demo.py"
def call(*args):
    return subprocess.run([sys.executable,"-B",str(cli),*map(str,args)],capture_output=True,text=True,timeout=40)
def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()
def run(d,f,c,s,code=0):
    p=call("run","--fixture",f,"--case",c,"--seed",s,"--out",d)
    assert p.returncode==code,(p.returncode,p.stdout,p.stderr)
    r=json.loads((d/"receipt.json").read_text())
    assert r["synthetic"] is True and r["status"]==("PASS" if code==0 else "FAIL")
    assert (r["fixture"],r["case"],r["seed"])==(f,c,s)
    assert r["source_sha256"]==sha(Path("integrations/web/lab_fixtures/cart")/(f+".py"))
    return r
import secrets
with tempfile.TemporaryDirectory() as tmp:
    seed=secrets.randbelow(1000000)+1
    a,b=[run(Path(tmp)/str(i),'fixed','restart',seed) for i in range(2)]
    assert a['run'] and b['run'] and a['run']!=b['run']
    sys.path.insert(0,str(Path('integrations/web').resolve()))
    import lab_grade as g
    for i,r in enumerate([a,b]):
        d=Path(tmp)/str(i)
        observed=g.outcome_digest(g.normalize(g.read_trace(str(d/'trace.jsonl')),g.read_store(str(d/'store.sqlite3'))))
        assert observed==r['outcome_digest']==a['outcome_digest']
PY
