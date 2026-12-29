"""Single-user, loopback-only simulator."""
import json
import re
from http.server import HTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from paper import PaperAccount


class DemoModel:
    """Example adapter. Receives a quote and emits no trading order."""
    def evaluate(self, quote):
        return {'signal': 'HOLD', 'code': quote['code'], 'price': quote['price']}


class Registry:
    def __init__(self):
        self.models = {}
        self.register('demo', '示例模型', DemoModel())

    def register(self, key, name, adapter):
        if not re.fullmatch('[a-z0-9_-]{1,32}', key) or key in self.models:
            raise ValueError('无效或重复的模型标识')
        self.models[key] = (dict(id=key, name=name, status='candidate'), adapter)

    def action(self, key, action, body):
        info, adapter = self.models[key]
        if action == 'status':
            allowed = {'candidate': ('running', 'archived'), 'running': ('candidate',),
                       'archived': ('candidate',)}
            if body['status'] not in allowed[info['status']]:
                raise ValueError('不支持此状态变更')
            info['status'] = body['status']
            return info
        if info['status'] != 'running':
            raise ValueError('请先开始试运行')
        if not re.fullmatch('[0-9]{6}', body['code']) or type(body['price']) not in (int, float) or not 0 < body['price'] <= 1e6:
            raise ValueError('无效的示例行情')
        return adapter.evaluate(dict(code=body['code'], price=body['price']))


account = PaperAccount()
registry = Registry()


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args):
        super().__init__(*args, directory=str(Path(__file__).parent / 'dist'))

    def reply(self, result, status=200):
        data = json.dumps(result, allow_nan=False).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(data)

    def valid_host(self):
        return self.headers.get('Host') == f'127.0.0.1:{self.server.server_port}'

    def do_GET(self):
        if not self.valid_host():
            return self.send_error(403)
        if self.path == '/api/paper/account':
            return self.reply(account.snapshot())
        if self.path == '/api/models':
            return self.reply([info for info, _ in registry.models.values()])
        if self.path == '/' or re.fullmatch(r'/assets/[\w.-]+\.(css|js)', self.path):
            return super().do_GET()
        self.send_error(404)

    def do_POST(self):
        if not self.valid_host() or self.headers.get('Origin', 'http://' + self.headers['Host']) != 'http://' + self.headers['Host']:
            return self.send_error(403)
        try:
            size = int(self.headers.get('Content-Length', 0))
            if not 0 < size <= 4096 or self.headers.get_content_type() != 'application/json':
                raise ValueError
            body = json.loads(self.rfile.read(size))
            if not isinstance(body, dict):
                raise ValueError
            if self.path in ('/api/paper/buy', '/api/paper/sell'):
                result = account.order(self.path.split('/')[-1].upper(), body['code'], body['price'], body['qty'])
            elif self.path == '/api/paper/reset':
                account.__init__()
                result = account.snapshot()
            elif match := re.fullmatch(r'/api/models/([a-z0-9_-]+)/(status|evaluate)', self.path):
                result = registry.action(*match.groups(), body)
            else:
                return self.reply({'reason': '未知接口'}, 404)
        except (ValueError, KeyError, TypeError, OverflowError, RecursionError) as exc:
            return self.reply({'reason': str(exc) if type(exc) is ValueError and str(exc) else '请求参数错误'}, 400)
        self.reply(result)


if __name__ == '__main__':
    print('http://127.0.0.1:8765')
    HTTPServer(('127.0.0.1', 8765), Handler).serve_forever()
