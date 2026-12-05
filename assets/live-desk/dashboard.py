"""Serve an upgraded dashboard while the existing capture engine keeps running.

All account mutations go through the original server. This process never starts
an engine, recovers sessions or changes recording ownership.
"""
import argparse
import json
import re
import secrets
import signal
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from urllib.parse import urlparse

from app import make_handler
from store import Store


def attached_handler(upstream, port):
    def read_state():
        with urllib.request.urlopen(upstream + '/api/state', timeout=5) as response:
            return json.load(response)

    data = read_state()
    store = Store(data['data_dir'], recover=False)
    parent = make_handler(store, None, secrets.token_urlsafe(32), port)

    class Dashboard(parent):
        def get(self):
            if urlparse(self.path).path == '/api/state':
                try:
                    self.engine_version = read_state().get('version', 'unknown')
                except (OSError, ValueError):
                    return self.reply({'error': '采集后台未运行，请重新启动直播采集台'}, 503)
            return super().get()

        def reply(self, data, *args, **kwargs):
            if isinstance(data, dict) and 'accounts' in data and 'sessions' in data:
                data['engine_version'] = getattr(self, 'engine_version', data['version'])
            return super().reply(data, *args, **kwargs)

        def post(self, data):
            path = urlparse(self.path).path
            # Upgrade the UI without interrupting an older engine's active video.
            if path == '/api/monitoring/pause-all' and read_state().get('version') == '1.2.0':
                with store.lock:
                    count = store.one('SELECT COUNT(*) AS n FROM accounts WHERE enabled=1')['n']
                    store.run('UPDATE accounts SET enabled=0')
                # The existing engine observes enabled=0 and cancels its tasks.
                store.event(None, '已停止全部监控（兼容运行中的旧版后台）')
                return self.reply({'ok': True, 'disabled_accounts': count})
            if path == '/api/accounts' or path.startswith('/api/accounts/') or path == '/api/monitoring/pause-all':
                try:
                    with urllib.request.urlopen(upstream + '/', timeout=5) as response:
                        html = response.read().decode('utf-8')
                    match = re.search(r'<meta name="csrf-token" content="([^"]+)"', html)
                    if not match:
                        return self.reply({'error': '采集后台校验失败，请重新打开页面'}, 503)
                    request = urllib.request.Request(upstream + path, data=json.dumps(data).encode(),
                        headers={'Content-Type': 'application/json', 'X-CSRF-Token': match[1]}, method='POST')
                    with urllib.request.urlopen(request, timeout=30) as response:
                        return self.reply(json.load(response), response.status)
                except urllib.error.HTTPError as exc:
                    return self.reply(json.loads(exc.read()), exc.code)
                except (OSError, ValueError):
                    return self.reply({'error': '无法连接采集后台，请检查原服务是否运行'}, 503)
            return super().post(data)
    return Dashboard


def main():
    parser = argparse.ArgumentParser(description='不中断现有录像，启用新版控制台')
    parser.add_argument('--upstream-port', type=int, default=8876)
    parser.add_argument('--port', type=int, default=8878)
    args = parser.parse_args()
    if args.port == args.upstream_port:
        parser.error('界面端口需与采集后台端口不同')
    server = ThreadingHTTPServer(('127.0.0.1', args.port), attached_handler(f'http://127.0.0.1:{args.upstream_port}', args.port))
    server.daemon_threads = True
    def stop(*_):
        threading.Thread(target=server.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    print(f'新版控制台：http://127.0.0.1:{args.port}（录像由原后台持续采集）', flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
