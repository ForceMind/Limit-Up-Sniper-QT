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
    def __init__(self, *, seed=True):
        self.models = {}
        self.accounts = {}
        self.factories = {'demo': DemoModel}
        if seed:
            self.register('demo', '示例模型', DemoModel())

    def register(self, key, name, adapter):
        if (not isinstance(key, str) or not re.fullmatch('[a-z0-9_-]{1,32}', key)
                or key in self.models or key in {'import', 'accounts'}):
            raise ValueError('无效或重复的模型标识')
        if not isinstance(name, str) or not name.strip() or len(name) > 80 or not name.isprintable():
            raise ValueError('无效的模型名称')
        self.models[key] = (dict(id=key, name=name.strip(), status='candidate'), adapter)
        self.accounts[key] = PaperAccount()

    def import_models(self, body):
        items = body.get('models')
        if set(body) != {'models'} or not isinstance(items, list) or not 1 <= len(items) <= 100:
            raise ValueError('请提供包含 1 至 100 个模型的 models 数组')
        staged = Registry(seed=False)
        skipped = 0
        for item in items:
            if not isinstance(item, dict) or set(item) != {'id', 'name', 'adapter'}:
                raise ValueError('每个模型仅接受 id、name 和 adapter')
            key = item['id']
            if key in self.models or key in staged.models:
                skipped += 1
                continue
            factory = self.factories.get(item['adapter'])
            if factory is None:
                raise ValueError('未注册的模型适配器')
            staged.register(key, item['name'], factory())
        # Publish only after every model has passed validation.
        self.models.update(staged.models)
        self.accounts.update(staged.accounts)
        return dict(imported=len(staged.models), skipped=skipped, failed=0)

    def snapshot(self, key):
        return dict(self.accounts[key].snapshot(), initial_capital=1_000_000, listed=False)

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
        result = adapter.evaluate(dict(code=body['code'], price=body['price']))
        if not isinstance(result, dict) or result.get('signal') not in ('BUY', 'SELL', 'HOLD'):
            raise ValueError('模型返回的信号无效')
        signal = result['signal']
        if signal != 'HOLD':
            self.accounts[key].order(signal, body['code'], body['price'], result['qty'])
        return dict(signal=signal, code=body['code'], price=body['price'])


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
            return self.reply(dict(models=[info for info, _ in registry.models.values()], market_holidays=[]))
        if match := re.fullmatch(r'/api/models/([a-z0-9_-]+)(/account)?', self.path):
            key = match[1]
            if key not in registry.models:
                return self.reply({'reason': '模型不存在'}, 404)
            return self.reply(registry.snapshot(key) if match[2] else registry.models[key][0])
        if self.path == '/' or re.fullmatch(r'/assets/[\w.-]+\.(css|js)', self.path):
            return super().do_GET()
        self.send_error(404)

    def same_origin(self):
        host = 'http://127.0.0.1:' + str(self.server.server_port)
        return self.valid_host() and self.headers.get('Origin', host) == host

    def do_DELETE(self):
        if not self.same_origin():
            return self.send_error(403)
        match = re.fullmatch(r'/api/models/([a-z0-9_-]+)', self.path)
        if not match or match[1] not in registry.models:
            return self.reply({'reason': '模型不存在'}, 404)
        key = match[1]
        if registry.models[key][0]['status'] != 'archived':
            return self.reply({'reason': '请先归档模型'}, 409)
        del registry.models[key], registry.accounts[key]
        self.reply(dict(status='ok', deleted=key))

    def do_POST(self):
        if not self.same_origin():
            return self.send_error(403)
        try:
            size = int(self.headers.get('Content-Length', 0))
            limit = 65536 if self.path == '/api/models/import' else 4096
            if not 0 < size <= limit or self.headers.get_content_type() != 'application/json':
                raise ValueError
            body = json.loads(self.rfile.read(size))
            if not isinstance(body, dict):
                raise ValueError
            if self.path in ('/api/paper/buy', '/api/paper/sell'):
                result = account.order(self.path.split('/')[-1].upper(), body['code'], body['price'], body['qty'])
            elif self.path == '/api/paper/reset':
                account.__init__()
                result = account.snapshot()
            elif self.path == '/api/models/import':
                result = registry.import_models(body)
            elif match := re.fullmatch(r'/api/models/([a-z0-9_-]+)/(status|evaluate)', self.path):
                if match[1] not in registry.models:
                    return self.reply({'reason': '模型不存在'}, 404)
                result = registry.action(*match.groups(), body)
            else:
                return self.reply({'reason': '未知接口'}, 404)
        except (ValueError, KeyError, TypeError, OverflowError, RecursionError) as exc:
            return self.reply({'reason': str(exc) if type(exc) is ValueError and str(exc) else '请求参数错误'}, 400)
        self.reply(result)


if __name__ == '__main__':
    print('http://127.0.0.1:8765')
    HTTPServer(('127.0.0.1', 8765), Handler).serve_forever()
