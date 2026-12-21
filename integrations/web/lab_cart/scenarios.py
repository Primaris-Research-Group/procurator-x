"""Public scenario scripts for the cart lab (X-LAB packet 07). A script says what the test client does; it never says what the
store should end up holding. Expectations live with the grader (graders.json, and held-out variants in the controller's
private directory), never here and never in a builder's view.

Each script's digest is pinned in catalog.json. The lab runs the script from this file (part of the lab image), never one
from the repository under test, so an implementation worker cannot change a case by editing its own tree.
"""
import hashlib
import json

SCRIPTS = {
    'cart.retry.v1': {'version': '1.0.0', 'steps': [
        {'op': 'add', 'sku': '$sku', 'qty': 1, 'lose_response': 1},       # the server commits, the client never hears back
        {'op': 'view'}]},
    'cart.lifecycle.v1': {'version': '1.2.0', 'steps': [
        {'op': 'add', 'sku': '$sku', 'qty': 1},
        {'op': 'set_qty', 'sku': '$sku', 'qty': 2},
        {'op': 'remove', 'sku': '$sku'},
        {'op': 'view'}]},
    'cart.restart.v1': {'version': '1.0.0', 'steps': [
        {'op': 'add', 'sku': '$sku', 'qty': 1, 'lose_response': 1, 'restart_before_retry': True},   # the app restarts; the store stays
        {'op': 'view'}]},
}
OPS = ('add', 'set_qty', 'remove', 'view', 'restart')
FIELDS = {'op', 'sku', 'qty', 'lose_response', 'restart_before_retry'}
# What the cart lab image can do, and which step needs which (packet 08: a designed scenario may use only these).
CAPABILITIES = {'cart-api': 'add, set quantity, remove and view through the cart API',
                'lossy-network': 'lose a response after the server committed (lose_response)',
                'app-restart': 'restart the app between requests, keeping the store (restart, restart_before_retry)',
                'synthetic-clock': 'a clock that moves only with requests'}


def needs(script):
    """The capabilities a script uses."""
    out = {'cart-api', 'synthetic-clock'}
    for s in script.get('steps') or []:
        if isinstance(s, dict):
            if s.get('lose_response'):
                out.add('lossy-network')
            if s.get('op') == 'restart' or s.get('restart_before_retry'):
                out.add('app-restart')
    return out


def canon(v):
    return json.dumps(v, sort_keys=True, separators=(',', ':'), ensure_ascii=True)


def script_digest(script):
    return 'sha256:' + hashlib.sha256(canon(script).encode()).hexdigest()


def check(script):
    """Problems with a script ([] when it is well formed). Variants sent by the controller go through the same check."""
    if not isinstance(script, dict) or set(script) != {'version', 'steps'} or not isinstance(script['steps'], list) or not script['steps']:
        return ['a script is {version, steps: [...]}']
    out = []
    for i, s in enumerate(script['steps']):
        if not isinstance(s, dict) or s.get('op') not in OPS:
            out.append('step %d: op is one of %s' % (i, ', '.join(OPS)))
        elif set(s) - FIELDS:
            out.append('step %d: unknown fields %s' % (i, sorted(set(s) - FIELDS)))
        elif not isinstance(s.get('lose_response', 0), int) or not 0 <= s.get('lose_response', 0) <= 3:
            out.append('step %d: lose_response is 0 to 3' % i)
    return out
