"""The attached UI must delegate account actions to the running engine."""
import json
import re
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from app import make_handler
from dashboard import attached_handler
from store import Store


class FakeEngine:
    def __init__(self):
        self.cancelled = []

    def cancel(self, aid):
        self.cancelled.append(aid)


class DashboardTest(unittest.TestCase):
    def test_proxy_actions_and_csrf(self):
        with tempfile.TemporaryDirectory() as root:
            store, engine = Store(root), FakeEngine()
            original = ThreadingHTTPServer(('127.0.0.1', 0), lambda *args: None)
            old_port = original.server_port
            original.RequestHandlerClass = make_handler(store, engine, 'original-token', old_port)
            worker = threading.Thread(target=original.serve_forever, daemon=True)
            worker.start()
            attached = None
            try:
                attached = ThreadingHTTPServer(('127.0.0.1', 0), lambda *args: None)
                port = attached.server_port
                attached.RequestHandlerClass = attached_handler(f'http://127.0.0.1:{old_port}', port)
                threading.Thread(target=attached.serve_forever, daemon=True).start()
                base = f'http://127.0.0.1:{port}'
                with urllib.request.urlopen(base) as response:
                    token = re.search(r'<meta name="csrf-token" content="([^"]+)"', response.read().decode())[1]
                self.assertNotEqual(token, 'original-token')
                def post(path, data, csrf=token):
                    request = urllib.request.Request(base+path, data=json.dumps(data).encode(),
                        headers={'Content-Type':'application/json','X-CSRF-Token':csrf,'Origin':base})
                    with urllib.request.urlopen(request) as response:
                        return json.load(response)
                with self.assertRaises(urllib.error.HTTPError) as error:
                    post('/api/accounts', {}, csrf='wrong')
                self.assertEqual(error.exception.code, 403)
                aid = post('/api/accounts', {'name':'隔离代理测试','platform':'douyin',
                    'url':'https://live.douyin.com/12345','config':{}})['id']
                post(f'/api/accounts/{aid}/start', {})
                self.assertEqual(store.account(aid)['enabled'], 1)
                post(f'/api/accounts/{aid}/pause', {})
                self.assertEqual(store.account(aid)['enabled'], 0)
                self.assertEqual(engine.cancelled, [aid])
                with urllib.request.urlopen(base+'/api/state') as response:
                    state = json.load(response)
                    self.assertEqual(len(state['accounts']), 1)
            finally:
                if attached:
                    attached.shutdown()
                    attached.server_close()
                original.shutdown()
                original.server_close()


if __name__ == '__main__':
    unittest.main()
