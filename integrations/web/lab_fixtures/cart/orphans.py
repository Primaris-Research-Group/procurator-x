"""Cart service, idempotent adds but an old removal bug: remove sets quantity 0 and the row stays behind."""


class Cart:
    def __init__(self, store, clock):
        self.store, self.clock = store, clock
        store.execute('CREATE TABLE IF NOT EXISTS cart_items (id INTEGER PRIMARY KEY AUTOINCREMENT, sku TEXT, qty INTEGER, request_id TEXT UNIQUE, at INTEGER)')

    def handle(self, method, path, body):
        if method == 'POST' and path == '/cart/items':
            self.store.execute('INSERT OR IGNORE INTO cart_items (sku, qty, request_id, at) VALUES (?,?,?,?)', (body['sku'], body['qty'], body['request_id'], self.clock()))
            return 201, {'ok': True}
        if method == 'PUT' and path == '/cart/items':
            self.store.execute('UPDATE cart_items SET qty=? WHERE sku=?', (body['qty'], body['sku']))
            return 200, {'ok': True}
        if method == 'DELETE' and path == '/cart/items':
            self.store.execute('UPDATE cart_items SET qty=0 WHERE sku=?', (body['sku'],))
            return 200, {'ok': True}
        if method == 'GET' and path == '/cart':
            rows = self.store.execute('SELECT sku, MAX(qty) FROM cart_items WHERE qty > 0 GROUP BY sku ORDER BY sku', ())
            return 200, {'lines': [{'sku': s, 'qty': q} for s, q in rows]}
        return 404, {'error': 'not found'}


def make_app(store, clock):
    return Cart(store, clock)
