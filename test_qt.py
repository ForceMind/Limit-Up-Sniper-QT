import json
import threading
import unittest
from datetime import date
from http.client import HTTPConnection
from http.server import HTTPServer

import server
from paper import PaperAccount


class SimulatorTests(unittest.TestCase):
    def test_orders(self):
        today = date(2026, 1, 5)
        a = PaperAccount(lambda: today)
        a.order('BUY', '000001', 10, 100)
        self.assertEqual(a.cash, 998994.99)
        self.assertEqual(a.snapshot()['positions'][0]['available_qty'], 0)
        with self.assertRaises(ValueError):
            a.order('SELL', '000001', 11, 100)
        today = date(2026, 1, 6)
        a.order('SELL', '000001', 11, 100)
        self.assertEqual(a.snapshot()['total_pnl'], 89.43)
        self.assertEqual(a.positions, {})

    def test_invalid_input(self):
        a = PaperAccount()
        for code, price, qty in [('x', 10, 100), ('000001', -1, 100),
                                 ('000001', float('nan'), 100), ('000001', 10, 99),
                                 ('000001', 10000, 100), ('000001', True, 100)]:
            with self.assertRaises(ValueError):
                a.order('BUY', code, price, qty)
        self.assertEqual(a.trades, [])
        self.assertEqual(a.cash, 1_000_000)

    def test_model_orders_are_isolated(self):
        class Example:
            def evaluate(self, quote):
                return {'signal': 'BUY', 'qty': 100}
        reg = server.Registry()
        reg.factories['sample'] = Example
        reg.import_models({'models': [dict(id='sample', name='sample', adapter='sample')]})
        reg.action('sample', 'status', {'status': 'running'})
        reg.action('sample', 'evaluate', dict(code='000001', price=10))
        self.assertEqual(reg.snapshot('sample')['cash'], 998994.99)
        self.assertEqual(reg.snapshot('demo')['recent_trades'], [])
        self.assertEqual(server.account.snapshot()['recent_trades'], [])

    def test_http(self):
        server.registry = server.Registry()
        server.account = PaperAccount()
        with HTTPServer(('127.0.0.1', 0), server.Handler) as http:
            thread = threading.Thread(target=http.serve_forever, daemon=True)
            thread.start()
            def call(path, body=None, status=200, origin=None, method=None):
                headers = {'Content-Type': 'application/json'}
                if origin:
                    headers['Origin'] = origin
                conn = HTTPConnection(*http.server_address, timeout=3)
                try:
                    conn.request(method or ('POST' if body is not None else 'GET'), '/api/' + path,
                                 json.dumps(body) if body is not None else None, headers)
                    r = conn.getresponse()
                    self.assertEqual(r.status, status)
                    if status == 200:
                        return json.load(r)
                finally:
                    conn.close()
            try:
                quote = dict(code='000001', price=10)
                self.assertEqual(call('models')['models'][0]['status'], 'candidate')
                item = dict(id='example', name='Example', adapter='demo')
                invalid = dict(item, id='bad', adapter='unknown')
                call('models/import', {'models': [item, invalid]}, 400)
                call('models/example', status=404)
                call('models/import', {'models': [dict(item, code='invalid')]}, 400)
                self.assertEqual(call('models/import', {'models': [item, item]})['skipped'], 1)
                self.assertEqual(call('models/example')['status'], 'candidate')
                self.assertEqual(call('models/example/account')['positions'], [])
                call('models/example', status=409, method='DELETE')
                call('models/example/status', {'status': 'archived'})
                call('models/example', status=403, method='DELETE', origin='http://example.invalid')
                call('models/example', method='DELETE')
                call('models/example/account', status=404)
                call('models/demo/evaluate', quote, 400)
                call('models/demo/status', {'status': 'running'})
                self.assertEqual(call('models/demo/evaluate', quote)['signal'], 'HOLD')
                self.assertEqual(call('paper/account')['recent_trades'], [])
                call('models/demo/status', {'status': 'archived'}, 400)
                for state in ('candidate', 'archived', 'candidate'):
                    call('models/demo/status', {'status': state})
                call('paper/buy', dict(quote, qty=100), 403, 'http://example.invalid')
                call('paper/buy', dict(quote, qty=100))
                self.assertEqual(len(call('paper/account')['recent_trades']), 1)
                call('paper/sell', dict(quote, qty=100), 400)
                self.assertEqual(call('paper/reset', {})['positions'], [])
                call('unknown', {}, 404)
            finally:
                http.shutdown()
                thread.join()
