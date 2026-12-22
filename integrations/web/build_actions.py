"""Owner build actions from the dashboard (0.44.0, Nov 21 2026).

The gateway plugin stays the ONLY writer of the build store (state/procurator-build). The dashboard never touches it: after it
has checked the owner (session, CSRF, and for an approval a fresh passkey assertion bound to the exact plan), it files an
action here. The plugin long-polls the broker's owner socket (`build_actions_wait`), runs the action through the same
validation and queue code Telegram uses, and returns a receipt (`build_action_done`). The dashboard shows the receipt.

  * Every action carries the browser's request id. A repeated click returns the first receipt; the same id with a
    different body is refused.
  * Kinds: prepare (a saved coding packet), approve (build id + plan digest + starting commit + passkey proof),
    notes, answers (names the open question id), cancel, confirm (v0.4.0 MA-07: a change a conversation proposed; op + code). Anything else is refused here and again in the plugin.
  * An action nobody picked up within two minutes is answered "the assistant is not running" instead of hanging;
    it is never run late.
Stored in the dashboard's sqlite file (table build_actions); receipts are kept 7 days.
"""
import json
import re
import threading
import time

KINDS = ('prepare', 'approve', 'notes', 'answers', 'cancel', 'confirm')   # v0.4.0 MA-07: confirm a proposed change
PICKUP_S = 120
REDELIVER_S = 30
KEEP_S = 7 * 86400
RID = re.compile(r'^[A-Za-z0-9_-]{8,64}$')
_shared = {}


def shared():
    if 'x' not in _shared:
        raise ValueError('The dashboard is not running, so there are no dashboard build actions.')
    return _shared['x']


class BuildActions:
    def __init__(self, sessions, now=time.time):
        self.s, self.now = sessions, now
        self.cv = threading.Condition()
        with self.s.db() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS build_actions(request_id TEXT PRIMARY KEY,kind TEXT,body TEXT,owner TEXT,created REAL,
                          delivered REAL,receipt TEXT,done REAL)''')
        _shared['x'] = self

    # ---------------------------------------------------------------- dashboard side (in-process only; not on any socket)
    def submit(self, kind, body, owner, request_id):
        if kind not in KINDS:
            raise ValueError('Unknown build action.')
        if not isinstance(request_id, str) or not RID.match(request_id):
            raise ValueError('Each build action needs a request id (8-64 letters, digits, - or _).')
        if not isinstance(owner, dict) or owner.get('principal') != 'owner':
            raise PermissionError('Only the owner can act on builds.')
        b = json.dumps(body, sort_keys=True)
        with self.cv:
            with self.s.db() as db:
                db.execute('DELETE FROM build_actions WHERE created<?', (self.now() - KEEP_S,))
                old = db.execute('SELECT * FROM build_actions WHERE request_id=?', (request_id,)).fetchone()
                if old:
                    if old['kind'] != kind or old['body'] != b:
                        raise ValueError('That request id was already used for a different action. Reload the page.')
                    return request_id
                db.execute('INSERT INTO build_actions VALUES(?,?,?,?,?,NULL,NULL,NULL)', (request_id, kind, b, json.dumps(owner, sort_keys=True), self.now()))
            self.cv.notify_all()
        return request_id

    def receipt(self, request_id, wait_s=0.0):
        """The plugin's receipt, waiting up to wait_s for it. {'pending': True} while it is on its way."""
        end = time.monotonic() + max(0.0, wait_s)
        while True:
            with self.cv:
                with self.s.db() as db:
                    r = db.execute('SELECT * FROM build_actions WHERE request_id=?', (request_id,)).fetchone()
                if not r:
                    return {'error': 'No such build action.'}
                if r['receipt']:
                    return json.loads(r['receipt'])
                if self.now() - r['created'] > PICKUP_S:
                    out = {'error': 'The assistant did not pick this up within two minutes (the gateway may be restarting). Nothing was done; try again.',
                           'not_run': True}
                    with self.s.db() as db:
                        db.execute('UPDATE build_actions SET receipt=?,done=? WHERE request_id=? AND receipt IS NULL', (json.dumps(out), self.now(), request_id))
                    return out
                left = end - time.monotonic()
                if left <= 0:
                    return {'pending': True, 'request_id': request_id}
                self.cv.wait(min(left, 0.5))

    # ---------------------------------------------------------------- plugin side (owner socket)
    def wait(self, timeout_s=20.0):
        end = time.monotonic() + min(max(float(timeout_s or 0), 0.0), 25.0)
        while True:
            with self.cv:
                with self.s.db() as db:
                    rows = db.execute('SELECT * FROM build_actions WHERE receipt IS NULL AND created>? AND (delivered IS NULL OR delivered<?) ORDER BY created LIMIT 5',
                                      (self.now() - PICKUP_S, self.now() - REDELIVER_S)).fetchall()
                    for r in rows:
                        db.execute('UPDATE build_actions SET delivered=? WHERE request_id=?', (self.now(), r['request_id']))
                if rows:
                    return {'actions': [{'request_id': r['request_id'], 'kind': r['kind'], 'body': json.loads(r['body']), 'owner': json.loads(r['owner'])} for r in rows]}
                left = end - time.monotonic()
                if left <= 0:
                    return {'actions': []}
                self.cv.wait(min(left, 1.0))

    def done(self, request_id, receipt):
        if not isinstance(receipt, dict):
            raise ValueError('receipt must be an object')
        with self.cv:
            with self.s.db() as db:
                n = db.execute('UPDATE build_actions SET receipt=?,done=? WHERE request_id=? AND receipt IS NULL', (json.dumps(receipt)[:20000], self.now(), str(request_id))).rowcount
            self.cv.notify_all()
        return {'ok': True, 'recorded': bool(n)}

    def call(self, action, a, privileged):
        if not privileged:
            raise ValueError('Only the owner socket handles build actions.')
        a = a if isinstance(a, dict) else {}
        if action == 'build_actions_wait':
            return self.wait(a.get('timeout_s', 20))
        if action == 'build_action_done':
            return self.done(a.get('request_id'), a.get('receipt'))
        raise ValueError('Unknown build action call.')


def broker_action(action, args, privileged):
    """0.46.1: the broker routes build_actions_wait and build_action_done here (addons/x.json, broker.actions)."""
    return shared().call(action, args, privileged)
