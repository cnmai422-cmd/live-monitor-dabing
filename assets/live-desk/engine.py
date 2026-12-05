import asyncio
import csv
import io
import json
import os
import shutil
import threading
import tempfile
import time
import uuid
from pathlib import Path

from providers import RoomBrowser, ffmpeg_path, resolve, PlatformAccessError
from timeline import package_data, utc, COMMENT_FIELDS, METRIC_FIELDS


def csv_bytes(rows, fields):
    out = io.StringIO(newline='')
    writer = csv.DictWriter(out, fieldnames=fields, extrasaction='ignore')
    writer.writeheader()
    for row in rows:
        safe = dict(row)
        # Prevent spreadsheet formula execution when opening exported comments.
        for key, value in safe.items():
            if isinstance(value, str) and value.lstrip().startswith(('=', '+', '-', '@')):
                safe[key] = "'" + value
        writer.writerow(safe)
    return ('\ufeff' + out.getvalue()).encode('utf-8')


class Engine:
    def __init__(self, store, browser_root=None):
        self.store = store
        self.browser_root = browser_root or store.root
        self.thread = None
        self.loop = None
        self.tasks = {}
        self.stopping = set()
        self.media_clocks = {}
        self.wake_events = {}
        self.logins = {}
        self.auth_versions = {}
        self.comment_wakes = {}
        self.shutdown_flag = False

    def start(self):
        self.thread = threading.Thread(target=lambda: asyncio.run(self.run()), daemon=True)
        self.thread.start()

    async def run(self):
        self.loop = asyncio.get_running_loop()
        while not self.shutdown_flag:
            accounts = self.store.rows('SELECT id FROM accounts WHERE enabled=1')
            wanted = {a['id'] for a in accounts}
            for aid in wanted:
                if aid not in self.tasks or self.tasks[aid].done():
                    self.stopping.discard(aid)
                    self.tasks[aid] = asyncio.create_task(self.watch(aid))
            for aid, task in list(self.tasks.items()):
                if aid not in wanted and not task.done() and aid not in self.stopping:
                    self.stopping.add(aid)
                    task.cancel()
            await asyncio.sleep(0.5)
        for aid, task in self.tasks.items():
            if aid not in self.stopping:
                self.stopping.add(aid)
                task.cancel()
        for task in self.logins.values():
            task.cancel()
        await asyncio.gather(*self.tasks.values(), *self.logins.values(), return_exceptions=True)

    def close(self):
        self.shutdown_flag = True
        if self.thread:
            self.thread.join(timeout=25)

    def cancel(self, aid):
        if self.loop:
            def stop():
                task = self.tasks.get(aid)
                if task and aid not in self.stopping:
                    self.stopping.add(aid)
                    task.cancel()
                login = self.logins.get(aid)
                if login:
                    login.cancel()
            self.loop.call_soon_threadsafe(stop)

    def check_now(self, aid):
        if self.loop:
            def wake():
                event = self.wake_events.get(aid)
                if event:
                    event.set()
            self.loop.call_soon_threadsafe(wake)

    def login(self, aid):
        if not self.loop:
            raise ValueError('引擎启动中，请稍后重试')
        a = self.store.account(aid)
        if a['enabled']:
            raise ValueError('请先暂停该账号，再打开登录窗口')
        if a['status'] not in ('paused', 'error', 'waiting'):
            raise ValueError('正在保存当前任务，请等待账号显示已暂停后再登录')
        if a['platform'] == 'demo':
            raise ValueError('模拟账号无需登录')
        def start():
            if aid not in self.logins or self.logins[aid].done():
                self.logins[aid] = asyncio.create_task(self.login_task(aid))
        self.loop.call_soon_threadsafe(start)

    def authenticate(self, aid):
        if not self.loop:
            raise ValueError('引擎启动中，请稍后重试')
        account = self.store.account(aid)
        if not account or account['platform'] == 'demo':
            raise ValueError('请选择真实平台账号')
        def start():
            if aid not in self.logins or self.logins[aid].done():
                self.logins[aid] = asyncio.create_task(self.login_task(aid, live=True))
        self.loop.call_soon_threadsafe(start)

    async def login_task(self, aid, live=False):
        browser = RoomBrowser(self.store.account(aid), self.browser_root / 'login' if live else self.browser_root)
        saved = opened = False
        last_cookie = None
        try:
            self.store.run("UPDATE accounts SET auth_status='waiting',auth_detail='请手动完成登录并关闭登录窗口，录像不受影响' WHERE id=?", (aid,))
            if not live:
                self.store.status(aid, 'login', '请在浏览器中登录；完成后关闭窗口，登录资料将保存')
            await browser.open(login=True)
            opened = True
            # Periodic saving means closing the window never loses the final valid cookie.
            while browser.context and browser.context.pages:
                cookie = await browser.cookie()
                if cookie and cookie != last_cookie:
                    a = self.store.account(aid)
                    if not a:
                        break
                    a['config']['cookie'] = cookie
                    self.store.run('UPDATE accounts SET config=? WHERE id=?', (json.dumps(a['config']), aid))
                    last_cookie, saved = cookie, True
                await asyncio.sleep(1)
        except asyncio.CancelledError:
            raise
        except Exception:
            # A manually closed browser is the normal completion path.
            a = self.store.account(aid)
            if a and not a['config'].get('cookie'):
                self.store.event(aid, '登录浏览器已关闭或无法启动；未保存 Cookie，可再次打开登录', 'warning')
        finally:
            try:
                await browser.close()
            except Exception:
                pass
            a = self.store.account(aid)
            if a:
                detail = '浏览器资料已保存，弹幕连接后可确认可用性' if saved else '未保存登录资料，请重试登录'
                self.store.run('UPDATE accounts SET auth_status=?,auth_detail=? WHERE id=?', ('saved' if saved else 'error', detail, aid))
                if not live:
                    self.store.status(aid, 'paused', '登录窗口已关闭；可启动监控')
                if saved:
                    self.auth_versions[aid] = self.auth_versions.get(aid, 0) + 1
                    wake = self.comment_wakes.get(aid)
                    if wake:
                        wake.set()
                    self.store.event(aid, '浏览器登录资料已更新；正在复验弹幕连接')

    def redact(self, aid, error):
        # Third-party errors can contain signed URLs and tokens; don't expose them.
        import re
        message = str(error) or type(error).__name__
        a = self.store.account(aid)
        if a and a['config'].get('cookie'):
            message = message.replace(a['config']['cookie'], '[Cookie]')
        return re.sub(r'https?://\S+', '[平台地址]', message)[:350]

    async def watch(self, aid):
        failures = 0
        signal = self.wake_events.setdefault(aid, asyncio.Event())
        try:
            while True:
                a = self.store.account(aid)
                if not a or not a['enabled']:
                    return
                if aid in self.logins and not self.logins[aid].done():
                    await asyncio.sleep(1)
                    continue
                access_delay = 0
                try:
                    signal.clear()
                    self.store.status(aid, 'checking', '正在检查开播状态')
                    info = await resolve(a)
                    failures = 0
                    if info['live']:
                        await self.record(a, info)
                    else:
                        self.store.status(aid, 'waiting', '未开播，等待下一次检测')
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    failures += 1
                    access_delay = exc.retry_after if isinstance(exc, PlatformAccessError) else 0
                    message = self.redact(aid, exc)
                    self.store.status(aid, 'error', message)
                    self.store.event(aid, message, 'error')
                delay = max(access_delay, min(300, a['config']['interval'] * 2 ** min(max(0, failures - 1), 3)))
                try:
                    await asyncio.wait_for(signal.wait(), timeout=delay)
                except asyncio.TimeoutError:
                    pass
        except asyncio.CancelledError:
            pass
        finally:
            self.wake_events.pop(aid, None)
            self.store.status(aid, 'paused', '监控已暂停，录制文件已保留')

    def offset(self, sid, timestamp, monotonic=None):
        if monotonic is not None and sid in self.media_clocks:
            return round((monotonic - self.media_clocks[sid]) * 1000)
        s = self.store.one('SELECT media_started FROM sessions WHERE id=?', (sid,))
        return round((timestamp - s['media_started']) * 1000) if s and s['media_started'] is not None else None

    def save_comment(self, sid, row):
        return self.store.add_comment(sid, row, self.offset(sid, row['timestamp'], row.get('received_monotonic')))

    def metric(self, sid, values, source):
        now = time.time()
        self.store.run('INSERT INTO metrics(session_id,timestamp,offset_ms,online,likes,views,source) VALUES(?,?,?,?,?,?,?)',
                       (sid, now, self.offset(sid, now, time.monotonic()), values.get('online'), values.get('likes'), values.get('views'), source))

    def comment_state(self, sid, status, detail):
        self.store.run('UPDATE sessions SET comment_status=?,comment_detail=? WHERE id=?', (status, detail, sid))

    def comment_permission(self, sid, a, info):
        if not a['config']['comments']:
            self.comment_state(sid, 'off', '该账号未开启评论采集')
            return
        current = self.store.one('SELECT comment_status FROM sessions WHERE id=?', (sid,))
        if info.get('comment_allowed') is False:
            if current['comment_status'] != 'disabled':
                self.comment_state(sid, 'disabled', '该直播间已关闭聊天与弹幕，没有观众评论可采集；视频录制不受影响')
                self.store.event(a['id'], '本直播间未开放评论，视频录制继续', 'info')
        elif current['comment_status'] == 'disabled' and info.get('comment_allowed') is True:
            self.comment_state(sid, 'connecting', '直播间已重新开放评论，正在连接')

    async def comments(self, a, sid):
        if a['platform'] == 'demo':
            self.comment_state(sid, 'demo', '本地模拟评论，非平台数据')
            i = 0
            while True:
                await asyncio.sleep(4)
                i += 1
                now = time.time()
                self.save_comment(sid, {'timestamp': now, 'received_monotonic': time.monotonic(),
                    'user': '模拟观众', 'text': f'本地测试评论 {i}（非平台数据）', 'source': 'demo'})
        retries = 0
        wake = self.comment_wakes.setdefault(a['id'], asyncio.Event())
        while True:
            wake.clear()
            fresh = self.store.account(a['id'])
            if fresh:
                a = fresh
            auth_version = self.auth_versions.get(a['id'], 0)
            retry_delay = min(300, 20 * 2 ** min(retries, 4))
            browser = RoomBrowser(a, self.browser_root)
            try:
                await browser.open()  # Background only; never raise a live-room window.
                permission = self.store.one('SELECT comment_status FROM sessions WHERE id=?', (sid,))['comment_status']
                if a['config']['comments'] and permission != 'disabled':
                    await browser.observe()
                opened = time.monotonic()
                self.store.run('UPDATE sessions SET comment_retry_at=NULL WHERE id=?', (sid,))
                next_metric = 0
                while True:
                    await asyncio.sleep(1)
                    if self.auth_versions.get(a['id'], 0) != auth_version:
                        break
                    permission = self.store.one('SELECT comment_status FROM sessions WHERE id=?', (sid,))['comment_status']
                    capture = a['config']['comments'] and permission not in ('disabled', 'off')
                    transport = browser.connection()
                    self.store.run('UPDATE sessions SET comment_connections=?,comment_last_frame=? WHERE id=?',
                                   (transport['connections'], transport['last_frame'], sid))
                    rows = await browser.drain()
                    count = sum(self.save_comment(sid, row) for row in rows) if capture else 0
                    if capture:
                        if count:
                            retries = 0
                            self.comment_state(sid, 'collecting', '正在接收并保存观众弹幕（后台运行）')
                        elif not transport['connected']:
                            self.comment_state(sid, 'connecting', '尚未建立弹幕消息连接，正在后台重试；录像继续')
                            if time.monotonic() - opened > 90:
                                raise RuntimeError('后台弹幕连接未建立，可能需要登录或平台暂不提供消息')
                        elif transport['parse_errors'] and transport['parse_errors'] >= transport['frames']:
                            raise RuntimeError('收到的弹幕消息无法解析，需要更新平台适配')
                        else:
                            last = self.store.one('SELECT comment_last_received FROM sessions WHERE id=?', (sid,))['comment_last_received']
                            if not last or time.time() - last > 90:
                                self.comment_state(sid, 'waiting', '弹幕消息连接已建立，暂未收到新的观众弹幕')
                    if time.monotonic() >= next_metric:
                        if hasattr(browser, 'access_issue'):
                            issue = await browser.access_issue()
                            if issue:
                                raise issue
                        values = await browser.metrics()
                        if any(v is not None for v in values.values()):
                            self.metric(sid, values, browser.metrics_source)
                        next_metric = time.monotonic() + a['config']['interval']
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                retries += 1
                permission = self.store.one('SELECT comment_status FROM sessions WHERE id=?', (sid,))['comment_status']
                retry_delay = min(600, max(retry_delay, exc.retry_after)) if isinstance(exc, PlatformAccessError) else retry_delay
                code = exc.code if isinstance(exc, PlatformAccessError) else 'error'
                detail = str(exc) if isinstance(exc, PlatformAccessError) else '弹幕连接异常，等待退避重连；录像继续，不会弹出直播间'
                self.store.run('UPDATE sessions SET comment_retry_at=?,comment_attempts=?,comment_last_error=? WHERE id=?',
                               (time.time() + retry_delay, retries, detail, sid))
                if permission not in ('disabled', 'off'):
                    self.comment_state(sid, code, detail)
                if retries == 1 or retries % 5 == 0:
                    self.store.event(a['id'], '弹幕/网页指标重连：' + self.redact(a['id'], exc), 'warning')
            finally:
                try:
                    # Preserve a final received batch when the user stops recording.
                    permission = self.store.one('SELECT comment_status FROM sessions WHERE id=?', (sid,))['comment_status']
                    if a['config']['comments'] and permission not in ('disabled', 'off') :
                        for row in await browser.drain():
                            self.save_comment(sid, row)
                except Exception:
                    pass
                try:
                    await browser.close()
                except Exception:
                    pass
            if self.auth_versions.get(a['id'], 0) != auth_version:
                retries = 0
                continue
            try:
                await asyncio.wait_for(wake.wait(), timeout=retry_delay)
            except asyncio.TimeoutError:
                pass

    async def progress(self, process, sid):
        while True:
            line = await process.stdout.readline()
            if not line:
                return
            if line.startswith(b'out_time_us='):
                try:
                    seconds = int(line.split(b'=')[1]) / 1000000
                    if seconds > 0:
                        session = self.store.one('SELECT media_started FROM sessions WHERE id=?', (sid,))
                        if session and session['media_started'] is None:
                            anchor = time.time() - seconds
                            self.media_clocks[sid] = time.monotonic() - seconds
                            self.store.run("UPDATE sessions SET media_started=?,clock_quality='ffmpeg_progress_estimate' WHERE id=?", (anchor, sid))
                            for table in ('comments', 'metrics'):
                                self.store.run(f'UPDATE {table} SET offset_ms=CAST(ROUND((timestamp-?)*1000) AS INTEGER) WHERE session_id=? AND offset_ms IS NULL', (anchor, sid))
                except ValueError:
                    pass

    async def stop_process(self, proc):
        if proc and proc.returncode is None:
            try:
                proc.stdin.write(b'q\n')
                await proc.stdin.drain()
                await asyncio.wait_for(proc.wait(), 12)
            except (asyncio.TimeoutError, BrokenPipeError, ConnectionResetError):
                if proc.returncode is None:
                    proc.terminate()
                    try:
                        await asyncio.wait_for(proc.wait(), 4)
                    except asyncio.TimeoutError:
                        proc.kill()
                        await proc.wait()

    async def record(self, a, info):
        binary = ffmpeg_path()
        if not binary:
            raise RuntimeError('未找到 FFmpeg，请安装后重启')
        if a['platform'] != 'demo' and not info['url']:
            raise RuntimeError('平台显示开播，但未取得可录制的流地址')
        if shutil.disk_usage(self.store.root).free < 1024 ** 3:
            raise RuntimeError('可用空间不足 1 GB，已停止开始新录制')
        sid = uuid.uuid4().hex[:16]
        folder = self.store.root / 'recordings' / a['id'] / sid
        folder.mkdir(parents=True)
        demo = a['platform'] == 'demo'
        self.store.run('INSERT INTO sessions(id,account_id,name,platform,started,status,folder,title,demo) VALUES(?,?,?,?,?,?,?,?,?)',
                       (sid, a['id'], a['name'], a['platform'], time.time(), 'starting', str(folder), info['title'], int(demo)))
        self.comment_state(sid, 'connecting', '正在连接评论页面')
        self.comment_permission(sid, a, info)
        command = [binary, '-hide_banner', '-loglevel', 'warning', '-y', '-progress', 'pipe:1', '-stats_period', '1']
        if demo:
            command += ['-re', '-f', 'lavfi', '-i', 'testsrc2=size=640x360:rate=25', '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=44100',
                        '-c:v', 'libx264', '-preset', 'ultrafast', '-g', '50', '-c:a', 'aac']
        else:
            command += ['-rw_timeout', '20000000', '-user_agent', info['headers'].get('user-agent', 'Mozilla/5.0')]
            headers = ''.join(f'{k}: {v}\r\n' for k, v in info['headers'].items() if k.lower() in ('cookie', 'referer'))
            if headers:
                command += ['-headers', headers]
            command += ['-i', info['url'], '-map', '0:v:0?', '-map', '0:a:0?', '-c', 'copy']
        command += ['-f', 'segment', '-segment_time', str(a['config']['segment_minutes'] * 60),
                    '-segment_format', 'mpegts', '-reset_timestamps', '1', '-segment_list', str(folder / 'segments.csv'),
                    '-segment_list_type', 'csv', str(folder / 'part-%05d.ts')]
        proc = comments = progress = None
        status, error = 'finished', None
        started = time.monotonic()
        try:
            # Raw ffmpeg stderr can include signed URLs. Do not persist it.
            proc = await asyncio.create_subprocess_exec(*command, stdin=asyncio.subprocess.PIPE,
                                                       stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            progress = asyncio.create_task(self.progress(proc, sid))
            comments = asyncio.create_task(self.comments(a, sid)) if a['config']['comments'] or not demo else None
            self.store.status(a['id'], 'recording', '已开播，正在录制' + (' · 本地模拟信号' if demo else ''))
            self.store.run("UPDATE sessions SET status='recording' WHERE id=?", (sid,))
            self.store.event(a['id'], '开始录制：' + sid + ('（模拟测试）' if demo else ''))
            next_check = 0
            offline = 0
            comment_reported = False
            while proc.returncode is None:
                await asyncio.sleep(1)
                if comments and comments.done() and not comment_reported:
                    exc = comments.exception()
                    current_comment = self.store.one('SELECT comment_status FROM sessions WHERE id=?', (sid,))
                    if current_comment['comment_status'] not in ('disabled', 'off'):
                        self.comment_state(sid, 'error', '评论页面连接失败，可检查登录或稍后重新监控；视频录制继续')
                    self.store.event(a['id'], '网页评论/指标采集已中断：' + self.redact(a['id'], exc or '页面已关闭'), 'error')
                    comment_reported = True
                if time.monotonic() >= next_check:
                    if shutil.disk_usage(self.store.root).free < 256 * 1024 ** 2:
                        raise RuntimeError('磁盘可用空间不足 256 MB，已保存并停止录制')
                    fresh = self.store.account(a['id'])
                    if fresh:
                        a = fresh
                    refresh_delay = a['config']['interval']
                    try:
                        current = info if demo else await resolve(a)
                        self.comment_permission(sid, a, current)
                        self.metric(sid, current['metrics'], 'demo' if demo else 'platform-response')
                        offline = offline + 1 if not current['live'] else 0
                        if offline >= 2:
                            break
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        if isinstance(exc, PlatformAccessError):
                            refresh_delay = max(refresh_delay, exc.retry_after)
                        self.store.event(a['id'], '数据刷新失败，录制继续：' + self.redact(a['id'], exc), 'warning')
                    next_check = time.monotonic() + refresh_delay
                if demo and time.monotonic() - started >= 60:
                    self.store.run('UPDATE accounts SET enabled=0 WHERE id=?', (a['id'],))
                    break
            if proc.returncode not in (None, 0):
                raise RuntimeError(f'录制流已断开（FFmpeg 返回 {proc.returncode}），现有分段已保留，将重新检测并建新场次')
        except asyncio.CancelledError:
            status = 'stopped'
            raise
        except Exception as exc:
            status, error = 'error', self.redact(a['id'], exc)
            raise
        finally:
            await self.stop_process(proc)
            for task in (comments, progress):
                if task and not task.done():
                    task.cancel()
            await asyncio.gather(*(t for t in (comments, progress) if t), return_exceptions=True)
            files = list(folder.glob('*.ts'))
            if not files or not any(f.stat().st_size > 0 for f in files):
                status, error = 'error', error or '录制未产生有效视频，请检查平台登录状态和流地址'
            ended = time.time()
            try:
                self.export(sid, final={'ended': ended, 'status': status, 'error': error})
            except Exception as exc:
                status, error = 'error', '录像已保留，但归档导出失败：' + self.redact(a['id'], exc)
            self.store.run('UPDATE sessions SET ended=?,status=?,error=? WHERE id=?', (ended, status, error, sid))
            self.media_clocks.pop(sid, None)
            self.store.event(a['id'], '录制结束：' + sid + ('；' + error if error else ''))

    def export(self, sid, final=None):
        s = self.store.one('SELECT * FROM sessions WHERE id=?', (sid,))
        if final:
            s.update(final)
        folder = Path(s['folder'])
        def write(name, data):
            if isinstance(data, str):
                data = data.encode('utf-8')
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(dir=folder, prefix='.export-', delete=False) as f:
                    temporary = Path(f.name)
                    f.write(data)
                os.replace(temporary, folder / name)
            finally:
                if temporary:
                    temporary.unlink(missing_ok=True)
        comments = self.store.rows('SELECT * FROM comments WHERE session_id=? ORDER BY id', (sid,))
        metrics = self.store.rows('SELECT * FROM metrics WHERE session_id=? ORDER BY id', (sid,))
        archive, mapping, chat, samples = package_data(s, comments, metrics, csv_bytes)
        for table, rows, fields in [('comments', chat, COMMENT_FIELDS), ('metrics', samples, METRIC_FIELDS)]:
            write(table + '.csv', csv_bytes(rows, fields))
            write(table + '.jsonl', ''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows))
        s['files'] = sorted(f.name for f in folder.glob('*.ts'))
        s['timing_note'] = 'offset_ms 相对首帧的估计录像时间；评论时间为浏览器显示接收时间，含直播和网络延迟；非平台原始发送时间。segments.csv 为分段对应的媒体起止秒数。'
        write('session.json', json.dumps(s, ensure_ascii=False, indent=2))
        write('timeline.json', json.dumps(mapping, ensure_ascii=False, indent=2))
        write('ai-alignment.zip', archive)
