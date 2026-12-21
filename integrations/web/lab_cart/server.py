"""The cart lab's site side (X-LAB packet 07), modeled on Core browse_bench's lab server: it plays everything around the app
under test. The datastore can be reset, the clock is synthetic, and the network can lose a response after the server has
committed. Every transition is written to the trace by the lab, not by the app.

The app is loaded from the read-only source tree (cart/app.py) and sees only `store.execute(sql, params)` and `clock()`.
"""
import importlib.util
import json
import os
import sqlite3

TICK_MS = 700                      # the synthetic clock moves this much per request: nothing depends on the wall clock


class LostResponse(Exception):
    """The server committed the request; the response never reached the client."""


class Store:
    """The app's datastore: one SQLite file in the lab's scratch directory (outside the source tree), one transaction per
    request. The lab measures each request's row changes itself."""

    def __init__(self, path):
        self.path = path
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.execute('PRAGMA journal_mode=DELETE')

    def execute(self, sql, params=()):
        return [tuple(r) for r in self.db.execute(sql, tuple(params)).fetchall()]

    def reset(self):
        self.db.close()
        os.remove(self.path)
        self.__init__(self.path)

    def close(self):
        self.db.close()


class CartLab:
    def __init__(self, source_dir, scratch_dir, run_id, clock_origin_ms, trace):
        self.source, self.scratch, self.run_id = source_dir, scratch_dir, run_id
        self.t, self.trace, self.app = int(clock_origin_ms), trace, None
        self.store = Store(os.path.join(scratch_dir, 'store.sqlite3'))
        self.boot()

    def clock(self):
        return self.t

    def log(self, kind, **kv):
        self.trace.write(json.dumps(dict(kv, kind=kind, t=self.t, run=self.run_id), sort_keys=True) + '\n')

    def boot(self):
        """(Re)start the app from the source tree: a fresh module and object, the same store."""
        path = os.path.join(self.source, 'cart', 'app.py')
        spec = importlib.util.spec_from_file_location('cart_app_%d' % self.t, path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.app = mod.make_app(self.store, self.clock)
        self.log('boot')

    def send(self, method, path, body, lose=False):
        """One request through the lab network. Commits, then either answers or loses the answer."""
        self.t += TICK_MS
        rid = (body or {}).get('request_id')
        self.log('request', method=method, path=path, rid=rid)
        before = self.store.db.total_changes
        self.store.execute('BEGIN')
        try:
            status, reply = self.app.handle(method, path, dict(body or {}))
            self.store.execute('COMMIT')
        except Exception as e:
            self.store.execute('ROLLBACK')
            status, reply = 500, {'error': type(e).__name__}
        self.log('commit', method=method, path=path, rid=rid, changes=self.store.db.total_changes - before, status=status)
        if lose:
            self.log('lost', method=method, path=path, rid=rid)
            raise LostResponse(path)
        self.log('response', method=method, path=path, rid=rid, status=status)
        return status, reply

    def close(self):
        self.store.close()
