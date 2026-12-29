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
def measure(d,n,distinct,boots):
    events=list(map(json.loads,(d/"trace.jsonl").read_text().splitlines()))
    posts=[x for x in events if x["kind"]=="commit" and x.get("method")=="POST"]
    assert posts and all(200<=x["status"]<300 for x in posts)
    assert sum(x["kind"]=="lost" for x in events)==1
    assert sum(x["kind"]=="retry" for x in events)==1
    assert sum(x["kind"]=="boot" for x in events)==boots
    assert len(posts)==distinct+1 and posts[0]["rid"]==posts[1]["rid"]
    assert len({x["rid"] for x in posts})==distinct
    assert sum(x["changes"] for x in posts)==n
    assert len([x for x in events if x["kind"]=="ui"][-1]["lines"])==1
    db=sqlite3.connect((d/"store.sqlite3").resolve().as_uri()+"?mode=ro&immutable=1",uri=True)
    try:
        db.execute("PRAGMA trusted_schema=OFF")
        actual=db.execute("SELECT count(*),sum(qty),count(distinct sku) FROM cart_items").fetchone()
        assert actual==(n,n,1),actual
    finally:
        db.close()
    r=json.loads((d/"receipt.json").read_text())
    assert (r["rows"],r["effects"],r["ui_lines"])==(n,n,1)
with tempfile.TemporaryDirectory() as tmp:
    for i,(f,c,s,rc,n) in enumerate([('fixed','restart',4242,0,1),('faulty','restart',4242,1,2),('fixed','twice',17,0,2),('faulty','twice',17,1,3),('overfit','retry',17,0,1),('overfit','retry',4242,1,2)]):
        d=Path(tmp)/str(i)
        run(d,f,c,s,rc)
        measure(d,n,2 if c=='twice' else 1,2 if c=='restart' else 1)
PY
