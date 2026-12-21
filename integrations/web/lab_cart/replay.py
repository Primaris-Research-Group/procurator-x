"""Run one cart case in a lab (X-LAB packet 07): the guest side of the cart fixture adapter, modeled on Core browse_bench's
replay. It plays the case's script with the test client against the lab server, then hands back the raw datastore, the trace
and a log. It grades nothing: grading reads the persisted store on the controller, outside the app's process.

    python3 -I replay.py JOB.json SOURCE_DIR OUT_DIR

The job comes from the controller (lab_service): scenario id and version, seed, run id and clock origin, and optionally a
held-out variant script. The script is taken from scenarios.py beside this file (the lab image), never from SOURCE_DIR.
"""
import json
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import scenarios  # noqa: E402
from server import CartLab, LostResponse  # noqa: E402

RETRIES = 3


class TestClient:
    """What a user's browser would do: send, and on a lost response retry with the same request id."""

    def __init__(self, lab, rng):
        self.lab, self.rng, self.n = lab, rng, 0

    def request_id(self):
        """Like a browser session's idempotency keys: unique per run, so they differ between runs of the same case."""
        self.n += 1
        return 'req-%s-%d-%08x' % (self.lab.run_id, self.n, self.rng.getrandbits(32))

    def call(self, method, path, body, lose, restart_before_retry=False):
        for attempt in range(RETRIES + 1):
            try:
                return self.lab.send(method, path, body, lose=attempt < lose)
            except LostResponse:
                if restart_before_retry:
                    self.lab.boot()
                self.lab.log('retry', method=method, path=path, rid=(body or {}).get('request_id'), attempt=attempt + 1)
        return None, None

    def view(self):
        status, reply = self.lab.send('GET', '/cart', {})
        self.lab.log('ui', lines=(reply or {}).get('lines'))
        return reply


def replay(job, source_dir, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    sc = job.get('scenario') or {}
    script = job.get('variant') or scenarios.SCRIPTS.get(sc.get('id'))
    log = open(os.path.join(out_dir, 'run.log'), 'w')
    with open(os.path.join(out_dir, 'trace.jsonl'), 'w') as trace:
        problems = scenarios.check(script) if script else ['unknown scenario %r' % sc.get('id')]
        if script and not job.get('variant') and script['version'] != sc.get('version'):
            problems.append('scenario %s is version %s here, %s in the job' % (sc.get('id'), script['version'], sc.get('version')))
        trace.write(json.dumps({'kind': 'case', 'scenario': sc.get('id'), 'version': sc.get('version'), 'seed': job.get('seed'),
                                'script_digest': scenarios.script_digest(script) if script else None, 'variant': bool(job.get('variant')),
                                'run': (job.get('run') or {}).get('id'), 't': (job.get('run') or {}).get('clock_origin')}, sort_keys=True) + '\n')
        if problems:
            log.write('refused: %s\n' % '; '.join(problems))
            return 2
        rng = random.Random(job.get('seed'))
        sku = 'W-%03d' % rng.randrange(1000)
        lab = CartLab(source_dir, out_dir, (job.get('run') or {}).get('id') or 'run', (job.get('run') or {}).get('clock_origin') or 0, trace)
        client = TestClient(lab, rng)
        try:
            for step in script['steps']:
                op, s = step['op'], step.get('sku', '$sku').replace('$sku', sku)
                log.write('%s %s\n' % (op, s))
                if op == 'add':
                    client.call('POST', '/cart/items', {'sku': s, 'qty': step.get('qty', 1), 'request_id': client.request_id()},
                                step.get('lose_response', 0), step.get('restart_before_retry', False))
                elif op == 'set_qty':
                    client.call('PUT', '/cart/items', {'sku': s, 'qty': step['qty']}, step.get('lose_response', 0))
                elif op == 'remove':
                    client.call('DELETE', '/cart/items', {'sku': s}, step.get('lose_response', 0))
                elif op == 'restart':
                    lab.boot()
                else:
                    client.view()
        except Exception as e:                     # the app crashed the lab: say so; the grader sees what was persisted
            lab.log('error', error=type(e).__name__)
            log.write('error: %s\n' % type(e).__name__)
        finally:
            lab.close()
    log.close()
    return 0


def main(argv):
    if len(argv) != 4:
        print('usage: replay.py JOB.json SOURCE_DIR OUT_DIR', file=sys.stderr)
        return 2
    with open(argv[1]) as f:
        job = json.load(f)
    return replay(job, argv[2], argv[3])


if __name__ == '__main__':
    sys.exit(main(sys.argv))
