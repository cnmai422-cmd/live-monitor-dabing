#!/usr/bin/env python3
import argparse
from playback import Playback, byte_range
import json
import mimetypes
import os
import secrets
import shutil
import signal
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse, unquote

from engine import Engine, csv_bytes
from providers import health, validate_url
from store import Store
from timeline import overview, aligned_row, segment_map, package_data, COMMENT_FIELDS, METRIC_FIELDS

BASE = Path(__file__).resolve().parent


def public_account(a):
    a = dict(a)
    config = json.loads(a['config']) if isinstance(a['config'], str) else dict(a['config'])
    config['has_cookie'] = bool(config.pop('cookie', ''))
    a['config'] = config
    return a


def validate_config(data):
    config = dict(data)
    config['interval'] = int(config.get('interval', 30))
    config['segment_minutes'] = int(config.get('segment_minutes', 30))
    if not 10 <= config['interval'] <= 3600:
        raise ValueError('检测间隔需在 10 至 3600 秒之间')
    if not 1 <= config['segment_minutes'] <= 180:
        raise ValueError('分段时长需在 1 至 180 分钟之间')
    if config.get('quality', 'OD') not in ('OD', 'BD', 'UHD', 'HD', 'SD', 'LD'):
        raise ValueError('无效画质')
    config['quality'] = config.get('quality', 'OD')
    config['comments'] = bool(config.get('comments', True))
    config['cookie'] = str(config.get('cookie', ''))
    if '\r' in config['cookie'] or '\n' in config['cookie'] or len(config['cookie']) > 50000:
        raise ValueError('Cookie 格式错误')
    config['comment_selector'] = str(config.get('comment_selector', ''))[:1000]
    return {k: config[k] for k in ('interval', 'segment_minutes', 'quality', 'comments', 'cookie', 'comment_selector')}


def make_handler(store, engine, token, port):
    playback = Playback(store.root)
    class Handler(BaseHTTPRequestHandler):
        server_version = 'LiveCapture/1.0'

        def log_message(self, *_):
            pass

        def reply(self, data, status=200, content_type='application/json; charset=utf-8', filename=None):
            if not isinstance(data, bytes):
                data = json.dumps(data, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('X-Frame-Options', 'DENY')
            if filename:
                self.send_header('Content-Disposition', f'attachment; filename="{filename}"')
            self.end_headers()
            self.wfile.write(data)

        def host_ok(self):
            return self.headers.get('Host') in (f'127.0.0.1:{port}', f'localhost:{port}')

        def do_GET(self):
            if not self.host_ok():
                return self.reply({'error': '仅允许本机访问'}, 403)
            try:
                self.get()
            except (ValueError, KeyError, TypeError) as exc:
                self.reply({'error': str(exc)}, 400)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception:
                self.reply({'error': '服务器处理失败，请查看运行终端'}, 500)
                import traceback
                traceback.print_exc()

        def get(self):
            p = urlparse(self.path)
            parts = p.path.strip('/').split('/')
            query = parse_qs(p.query)
            if p.path in ('/', '/app.js', '/style.css'):
                path = BASE / 'static' / ('index.html' if p.path == '/' else parts[0])
                data = path.read_bytes().replace(b'__CSRF_TOKEN__', token.encode())
                return self.reply(data, content_type=mimetypes.guess_type(path)[0] + '; charset=utf-8')
            if p.path == '/api/state':
                accounts = [public_account(a) for a in store.rows('SELECT * FROM accounts ORDER BY created DESC')]
                sessions = store.rows('''SELECT s.*, (SELECT COUNT(*) FROM comments c WHERE c.session_id=s.id) AS comment_count,
                    (SELECT online FROM metrics m WHERE m.session_id=s.id AND online IS NOT NULL ORDER BY id DESC LIMIT 1) AS online,
                    (SELECT likes FROM metrics m WHERE m.session_id=s.id AND likes IS NOT NULL ORDER BY id DESC LIMIT 1) AS likes,
                    (SELECT views FROM metrics m WHERE m.session_id=s.id AND views IS NOT NULL ORDER BY id DESC LIMIT 1) AS views
                    FROM sessions s ORDER BY started DESC LIMIT 100''')
                for s in sessions:
                    s['bytes'] = sum(f.stat().st_size for f in Path(s['folder']).glob('*.ts'))
                return self.reply({'accounts': accounts, 'sessions': sessions, 'health': health(),
                                   'version': '1.4.0', 'disk': {'free': shutil.disk_usage(store.root).free, 'total': shutil.disk_usage(store.root).total},
                                   'events': store.rows('SELECT * FROM events ORDER BY id DESC LIMIT 30'), 'now': time.time(),
                                   'data_dir': str(store.root)})
            if p.path == '/api/library':
                page = max(0, int(query.get('page', ['0'])[0]))
                limit = min(100, max(1, int(query.get('limit', ['20'])[0])))
                needle = query.get('q', [''])[0].strip()[:100]
                escaped = needle.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
                where = "WHERE s.name LIKE ? ESCAPE '\\' OR COALESCE(s.title,'') LIKE ? ESCAPE '\\' OR s.id LIKE ? ESCAPE '\\'" if needle else ''
                args = ('%' + escaped + '%',) * 3 if needle else ()
                total = store.one(f'SELECT COUNT(*) AS total FROM sessions s {where}', args)['total']
                items = store.rows(f'''SELECT s.*, (SELECT COUNT(*) FROM comments c WHERE c.session_id=s.id) AS comment_count
                    FROM sessions s {where} ORDER BY s.started DESC,s.id DESC LIMIT ? OFFSET ?''', (*args, limit, page * limit))
                for item in items:
                    item['bytes'] = sum(f.stat().st_size for f in Path(item['folder']).glob('*.ts'))
                return self.reply({'sessions': items, 'total': total, 'page': page, 'limit': limit})
            if len(parts) >= 3 and parts[:2] == ['api', 'sessions']:
                sid = parts[2]
                s = store.one('SELECT * FROM sessions WHERE id=?', (sid,))
                if not s:
                    return self.reply({'error': '场次不存在'}, 404)
                if len(parts) == 3:
                    comments = store.rows('SELECT * FROM (SELECT * FROM comments WHERE session_id=? ORDER BY id DESC LIMIT 500) ORDER BY id', (sid,))
                    metrics = store.rows('SELECT * FROM (SELECT * FROM metrics WHERE session_id=? ORDER BY id DESC LIMIT 1000) ORDER BY id', (sid,))
                    mapping = overview(s, comments, metrics)
                    return self.reply({'session': s,
                        'comments': [aligned_row(c, s, mapping['segments']) for c in comments],
                        'timeline': mapping,
                        'comment_summary': store.one('SELECT COUNT(*) AS total FROM comments WHERE session_id=?', (sid,)),
                        'metric_summary': store.one('SELECT COUNT(*) AS samples, MAX(online) AS online_peak FROM metrics WHERE session_id=?', (sid,)),
                        'metrics': metrics,
                        'files': [{'name': f.name, 'bytes': f.stat().st_size} for f in sorted(Path(s['folder']).glob('*')) if f.is_file()]})
                if parts[3] in ('preview-status', 'preview') and len(parts) == 5:
                    job = playback.jobs.get(parts[4])
                    if not job or job['session'] != sid:
                        return self.reply({'error': '预览不存在，请重新准备'}, 404)
                    if parts[3] == 'preview-status':
                        return self.reply(playback.public(parts[4]))
                    if job['status'] != 'ready':
                        return self.reply({'error': '视频还在准备中'}, 409)
                    f = job['path']
                    size = f.stat().st_size
                    try:
                        start, end = byte_range(self.headers.get('Range'), size)
                    except ValueError:
                        self.send_response(416)
                        self.send_header('Content-Range', f'bytes */{size}')
                        self.send_header('Content-Length', '0')
                        self.end_headers()
                        return
                    partial = bool(self.headers.get('Range'))
                    self.send_response(206 if partial else 200)
                    self.send_header('Content-Type', 'video/mp4')
                    self.send_header('Accept-Ranges', 'bytes')
                    self.send_header('Cache-Control', 'private, max-age=3600')
                    self.send_header('X-Content-Type-Options', 'nosniff')
                    self.send_header('Content-Length', str(end - start + 1))
                    if partial:
                        self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
                    self.end_headers()
                    with f.open('rb') as src:
                        src.seek(start)
                        remaining = end - start + 1
                        while remaining:
                            block = src.read(min(1024 * 1024, remaining))
                            if not block:
                                break
                            self.wfile.write(block)
                            remaining -= len(block)
                    return
                if parts[3] == 'ai-bundle':
                    comments = store.rows('SELECT * FROM comments WHERE session_id=? ORDER BY id', (sid,))
                    metrics = store.rows('SELECT * FROM metrics WHERE session_id=? ORDER BY id', (sid,))
                    archive, _, _, _ = package_data(s, comments, metrics, csv_bytes)
                    return self.reply(archive, content_type='application/zip', filename=f'{sid}-ai-alignment.zip')
                if parts[3] == 'export':
                    table = query.get('type', ['comments'])[0]
                    if table not in ('comments', 'metrics'):
                        raise ValueError('无效导出类型')
                    rows = store.rows(f'SELECT * FROM {table} WHERE session_id=? ORDER BY id', (sid,))
                    segments = segment_map(s)
                    rows = [aligned_row(row, s, segments) for row in rows]
                    fields = COMMENT_FIELDS if table == 'comments' else METRIC_FIELDS
                    return self.reply(csv_bytes(rows, fields), content_type='text/csv; charset=utf-8', filename=f'{sid}-{table}.csv')
                if parts[3] == 'file' and len(parts) == 5:
                    name = unquote(parts[4])
                    folder = Path(s['folder']).resolve()
                    f = (folder / name).resolve()
                    if f.parent != folder or not f.is_file() or f.suffix not in ('.ts', '.csv', '.json', '.jsonl', '.zip'):
                        return self.reply({'error': '文件不存在'}, 404)
                    # Stream large recordings rather than loading them into RAM.
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/octet-stream')
                    self.send_header('Content-Disposition', f'attachment; filename="{f.name}"')
                    self.send_header('Content-Length', str(f.stat().st_size))
                    self.end_headers()
                    with f.open('rb') as src:
                        shutil.copyfileobj(src, self.wfile, 1024 * 1024)
                    return
            self.reply({'error': '地址不存在'}, 404)

        def do_POST(self):
            if not self.host_ok() or self.headers.get('X-CSRF-Token') != token:
                return self.reply({'error': '请求校验失败，请刷新页面'}, 403)
            origin = self.headers.get('Origin')
            if origin and origin not in (f'http://127.0.0.1:{port}', f'http://localhost:{port}'):
                return self.reply({'error': '来源校验失败'}, 403)
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if length < 0 or length > 100000:
                    raise ValueError('请求过大')
                data = json.loads(self.rfile.read(length) or b'{}')
                self.post(data)
            except (ValueError, KeyError, TypeError) as exc:
                self.reply({'error': str(exc)}, 400)
            except Exception:
                self.reply({'error': '操作失败，请查看运行终端'}, 500)
                import traceback
                traceback.print_exc()

        def post(self, data):
            parts = urlparse(self.path).path.strip('/').split('/')
            if parts == ['api', 'monitoring', 'pause-all']:
                accounts = store.rows('SELECT id,enabled FROM accounts')
                store.run('UPDATE accounts SET enabled=0')
                for account in accounts:
                    engine.cancel(account['id'])
                store.event(None, '已停止全部监控，进行中的录像正在保存')
                return self.reply({'ok': True, 'disabled_accounts': sum(bool(a['enabled']) for a in accounts)})
            if len(parts) == 4 and parts[:2] == ['api', 'sessions'] and parts[3] == 'alignment':
                session = store.one('SELECT * FROM sessions WHERE id=?', (parts[2],))
                if not session:
                    return self.reply({'error': '场次不存在'}, 404)
                value = data.get('alignment_ms')
                if isinstance(value, bool) or not isinstance(value, int) or not -600000 <= value <= 600000:
                    raise ValueError('时间校正必须在前后 600 秒内，以整数毫秒提供')
                store.run('UPDATE sessions SET alignment_ms=? WHERE id=?', (value, session['id']))
                if session['ended']:
                    (engine or Engine(store)).export(session['id'])
                return self.reply({'ok': True, 'alignment_ms': value})
            if len(parts) == 4 and parts[:2] == ['api', 'sessions'] and parts[3] == 'preview':
                session = store.one('SELECT * FROM sessions WHERE id=?', (parts[2],))
                if not session:
                    return self.reply({'error': '场次不存在'}, 404)
                return self.reply(playback.prepare(session, str(data.get('name', ''))))
            if parts == ['api', 'accounts']:
                platform = data.get('platform')
                if platform not in ('douyin', 'kuaishou', 'demo'):
                    raise ValueError('请选择支持的平台')
                name = str(data.get('name', '')).strip()[:80]
                if not name:
                    raise ValueError('请填写账号备注')
                url = validate_url(platform, data.get('url', ''))
                aid = uuid.uuid4().hex[:12]
                config = validate_config(data.get('config', {}))
                with store.lock:
                    if platform != 'demo' and store.one('SELECT id FROM accounts WHERE platform=? AND url=?', (platform, url)):
                        raise ValueError('该直播间已在监控列表中，请使用或编辑现有账号')
                    store.run('INSERT INTO accounts(id,name,platform,url,config,created) VALUES(?,?,?,?,?,?)',
                              (aid, name, platform, url, json.dumps(config), time.time()))
                store.event(aid, '已添加账号：' + name)
                return self.reply({'id': aid}, 201)
            if len(parts) == 4 and parts[:2] == ['api', 'accounts']:
                aid, action = parts[2:]
                a = store.account(aid)
                if not a:
                    return self.reply({'error': '账号不存在'}, 404)
                if action == 'start':
                    if a['status'] == 'login':
                        raise ValueError('请先关闭登录窗口再启动监控')
                    with store.lock:
                        if a['platform'] != 'demo' and store.one('SELECT id FROM accounts WHERE id<>? AND platform=? AND url=? AND enabled=1', (aid, a['platform'], a['url'])):
                            raise ValueError('同一直播间已有账号在监控，已阻止重复录制')
                        store.run("UPDATE accounts SET enabled=1,status='waiting',detail='等待检测' WHERE id=?", (aid,))
                elif action == 'pause':
                    store.run('UPDATE accounts SET enabled=0 WHERE id=?', (aid,))
                    engine.cancel(aid)
                elif action == 'check':
                    if not a['enabled']:
                        raise ValueError('该账号已暂停，请先开启监控')
                    if store.one('SELECT id FROM sessions WHERE account_id=? AND ended IS NULL', (aid,)):
                        raise ValueError('正在录制，无需重复检测；不会中断当前录像')
                    engine.check_now(aid)
                elif action == 'authenticate':
                    engine.authenticate(aid)
                elif action == 'login':
                    engine.login(aid)
                elif action == 'update':
                    if a['enabled'] or a['status'] not in ('paused', 'error', 'waiting'):
                        raise ValueError('请先暂停监控并关闭登录窗口再编辑')
                    name = str(data.get('name', a['name'])).strip()[:80]
                    if not name:
                        raise ValueError('备注不能为空')
                    config = a['config']
                    incoming = data.get('config', {})
                    if not incoming.get('cookie'):
                        incoming.pop('cookie', None)
                    config.update(incoming)
                    if data.get('clear_cookie'):
                        config['cookie'] = ''
                    config = validate_config(config)
                    url = validate_url(a['platform'], data.get('url', a['url']))
                    with store.lock:
                        if url != a['url'] and a['platform'] != 'demo' and store.one('SELECT id FROM accounts WHERE id<>? AND platform=? AND url=?', (aid, a['platform'], url)):
                            raise ValueError('该直播间已在监控列表中，请使用现有账号')
                        store.run('UPDATE accounts SET name=?,url=?,config=? WHERE id=?', (name, url, json.dumps(config), aid))
                elif action == 'delete':
                    if a['enabled'] or a['status'] not in ('paused', 'error', 'waiting'):
                        raise ValueError('请先暂停该账号，再移除')
                    engine.cancel(aid)
                    store.run('DELETE FROM accounts WHERE id=?', (aid,))
                else:
                    raise ValueError('不支持的操作')
                return self.reply({'ok': True})
            self.reply({'error': '地址不存在'}, 404)
    return Handler


def main():
    parser = argparse.ArgumentParser(description='直播采集台 · 本地运行')
    parser.add_argument('--port', type=int, default=8876)
    parser.add_argument('--data', type=Path, default=BASE / 'data')
    parser.add_argument('--no-open', action='store_true')
    args = parser.parse_args()
    os.umask(0o077)
    args.data = args.data.resolve()
    args.data.mkdir(parents=True, exist_ok=True)
    # Do not let a second process mark active recordings as interrupted.
    import fcntl
    lock_file = (args.data / '.lock').open('a')
    try:
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print('该数据目录的采集台已在运行，请打开现有控制台。', flush=True)
        return
    store = Store(args.data.resolve())
    engine = Engine(store)
    try:
        server = ThreadingHTTPServer(('127.0.0.1', args.port), make_handler(store, engine, secrets.token_urlsafe(32), args.port))
    except OSError as exc:
        print(f'无法启动本机端口 {args.port}：{exc}。可使用 --port 指定其他端口。', flush=True)
        return
    server.daemon_threads = True
    engine.start()
    url = f'http://127.0.0.1:{args.port}'
    print(f'直播采集台已启动：{url}\n数据目录：{store.root}\n退出请按 Ctrl+C', flush=True)
    if not args.no_open:
        import webbrowser
        threading.Timer(1, lambda: webbrowser.open(url)).start()
    def stop(*_):
        threading.Thread(target=server.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        server.serve_forever()
    finally:
        print('正在停止录制并保存数据…', flush=True)
        engine.close()
        server.server_close()


if __name__ == '__main__':
    main()
