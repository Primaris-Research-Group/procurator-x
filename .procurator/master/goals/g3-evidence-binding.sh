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
with tempfile.TemporaryDirectory() as tmp:
    d=Path(tmp)/'evidence'
    r=run(d,'fixed','retry',17)
    receipt=d/'receipt.json'
    proof=sha(receipt)
    def check(h,rc):
        p=call("check","--dir",d,"--digest",h)
        assert p.returncode==rc,(p.stdout,p.stderr)
    check(proof,0)
    check('0'*64,2)
    p=call("run","--fixture","faulty","--case","retry","--seed",17,"--out",d)
    assert p.returncode==2 and sha(receipt)==proof
    for name in ['trace.jsonl','store.sqlite3','receipt.json']:
        path=d/name
        original=path.read_bytes()
        path.unlink()
        check(proof,2)
        path.write_bytes(original+b' ')
        check(proof,2)
        path.write_bytes(original)
        check(proof,0)
    r['rows']=88
    receipt.write_text(json.dumps(r))
    check(sha(receipt),2)
    other=Path(tmp)/'bad'
    run(other,'faulty','retry',17,1)
    p=call('check','--dir',other,'--digest',sha(other/'receipt.json'))
    assert p.returncode==1
PY
