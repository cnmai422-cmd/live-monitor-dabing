"""Live platform resolution. No simulated values are used by real adapters."""
import asyncio
import importlib.util
import os
import math
import json
import base64
import re
import shutil
import time
import zlib
from collections import deque
from pathlib import Path
from urllib.parse import urlparse
from douyin_messages import decode_chat_frame
from kuaishou_messages import decode_feed

# StreamGet's JavaScript signatures need Node. Playwright ships its own runtime.
_pw = importlib.util.find_spec('playwright')
if _pw:
    os.environ['PATH'] = str(Path(_pw.origin).parent / 'driver') + os.pathsep + os.environ.get('PATH', '')
_browser_path = Path(__file__).resolve().parent / '.browsers'
if _browser_path.exists():
    os.environ['PLAYWRIGHT_BROWSERS_PATH'] = str(_browser_path)

DEFAULT_SELECTORS = {
    'douyin': '[data-e2e="chat-message"], .webcast-chatroom___item',
    'kuaishou': '.chat-info, .live-chat-item, .comment-item',
}


def ffmpeg_path():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except (ImportError, RuntimeError):
        local = Path(__file__).resolve().parent.parent / '.runtime/bin/ffmpeg'
        return shutil.which('ffmpeg') or (str(local) if local.exists() else None)


def health():
    import sys
    return {
        'python': sys.version.split()[0],
        'ffmpeg': bool(ffmpeg_path()),
        'streamget': importlib.util.find_spec('streamget') is not None,
        'playwright': importlib.util.find_spec('playwright') is not None,
        'node': bool(shutil.which('node')),
        'chrome': Path('/Applications/Google Chrome.app').exists(),
    }


def validate_url(platform, value):
    if platform == 'demo':
        return 'demo://local'
    p = urlparse(value.strip())
    allowed = {'douyin': {'live.douyin.com'}, 'kuaishou': {'live.kuaishou.com'}}
    if platform not in allowed or p.scheme != 'https' or p.hostname not in allowed[platform] or p.port or p.username:
        raise ValueError('请输入所选平台的完整 HTTPS 直播间地址（live.douyin.com 或 live.kuaishou.com）')
    if not p.path.strip('/'):
        raise ValueError('直播间地址中缺少房间号或账号 ID')
    if platform == 'douyin' and not re.fullmatch(r'/\d+/?', p.path):
        raise ValueError('抖音请使用 https://live.douyin.com/数字房间号')
    if platform == 'kuaishou' and not re.fullmatch(r'/(?:u|profile)/[\w-]+/?', p.path):
        raise ValueError('快手请使用 https://live.kuaishou.com/u/账号ID 或 /profile/账号ID')
    return p._replace(query='', fragment='').geturl()


def number(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (float, int)):
        return int(value) if math.isfinite(value) and value >= 0 else None
    s = str(value).strip().replace(',', '')
    match = re.fullmatch(r'([\d.]+)\s*([万亿wW]?)\+?', s)
    if not match:
        return None
    try:
        return int(float(match[1]) * {'万': 10000, 'w': 10000, 'W': 10000, '亿': 100000000, '': 1}[match[2]])
    except ValueError:
        return None


def extract_metrics(raw, platform):
    # Only explicit platform fields; missing counters remain NULL.
    if platform == 'douyin':
        stats = raw.get('stats') or {}
        return {'online': number(raw.get('user_count') if raw.get('user_count') is not None else raw.get('user_count_str', stats.get('user_count_str'))),
                'likes': number(raw.get('like_count')),
                'views': number(stats.get('total_user') if stats.get('total_user') is not None else stats.get('total_user_str', raw.get('total_user')))}
    live = raw.get('liveStream') or raw.get('live_stream') or {}
    def first(*keys):
        for data in (raw, live):
            for key in keys:
                value = number(data.get(key))
                if value is not None:
                    return value
        return None
    return {'online': first('watchingCount', 'displayWatchingCount'), 'likes': first('likeCount', 'displayLikeCount'),
            'views': first('totalWatchingCount')}


class PlatformAccessError(RuntimeError):
    def __init__(self, code, message, retry_after=120):
        super().__init__(message)
        self.code, self.retry_after = code, retry_after


def access_error(message):
    text = str(message or '')
    if any(word in text for word in ('请求过快', '频繁', '操作太快', '访问过于', 'too many requests')):
        return PlatformAccessError('rate_limited', '平台提示请求过快，已暂停刷新并等待重试', 180)
    if any(word in text for word in ('验证码', '安全验证', 'captcha')):
        return PlatformAccessError('auth_required', '平台要求完成安全验证，请通过账号登录入口处理', 300)
    if any(word in text for word in ('请先登录', '登录后观看', '登录后访问')):
        return PlatformAccessError('auth_required', '平台要求登录后访问，请先完成账号登录', 300)
    return None


def kuaishou_state(html, url):
    """Decode the complete initial state; do not truncate nested JSON at gameInfo."""
    match = re.search(r'window\.__INITIAL_STATE__\s*=\s*', html)
    if not match:
        raise RuntimeError('快手未返回直播页面数据，可能需要登录或稍后重试')
    try:
        payload = html[match.end():]
        # The initial JS object contains bare undefined; quoted comment/title
        # strings must stay unchanged. Never evaluate the page's JavaScript.
        payload = re.sub(r'("(?:\\.|[^"\\])*")|\bundefined\b', lambda m: m[1] if m[1] is not None else 'null', payload)
        state, _ = json.JSONDecoder().raw_decode(payload)
        room = state['liveroom']['playList'][0]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise RuntimeError('快手直播页面结构发生变化或暂未加载完成') from exc
    live = room.get('liveStream') or {}
    plays = live.get('playUrls') or {}
    if isinstance(plays, dict):
        codec = plays.get('h264') or {}
    else:
        codec = plays[0] if plays else {}
    representations = (codec.get('adaptationSet') or {}).get('representation') or []
    if room.get('errorType'):
        issue = access_error(json.dumps(room['errorType'], ensure_ascii=False))
        if issue:
            raise issue
        raise RuntimeError('快手暂不提供该房间数据，请检查登录或直播状态')
    if not live and room.get('isLiving') is not False:
        raise RuntimeError('快手未返回有效的直播流数据')
    return {**room, 'type': 2, 'is_live': bool(representations), 'live_url': url,
            'anchor_name': (room.get('author') or {}).get('name', ''),
            'flv_url_list': representations}


async def fetch_kuaishou(client, url):
    from streamget.platforms.kuaishou.live_stream import async_req
    last = None
    for attempt in range(3):
        try:
            html = await asyncio.wait_for(async_req(url=url, proxy_addr=client.proxy_addr, headers=client.pc_headers), 15)
            return kuaishou_state(html, url)
        except (asyncio.CancelledError, PlatformAccessError):
            raise
        except Exception as exc:
            last = exc
            if attempt < 2:
                await asyncio.sleep(1 + attempt)
    raise RuntimeError('快手直播数据暂不可用，已重试三次；请检查网络或登录状态') from last


async def resolve(account):
    if account['platform'] == 'demo':
        return {'live': True, 'title': '本地模拟测试信号 · 非真实直播', 'url': None,
                'metrics': {'online': None, 'likes': None, 'views': None}, 'headers': {}}
    if not health()['streamget']:
        raise RuntimeError('缺少 streamget，请先运行「安装依赖.command」')
    from streamget import DouyinLiveStream, KwaiLiveStream
    cls = DouyinLiveStream if account['platform'] == 'douyin' else KwaiLiveStream
    client = cls(cookies=account['config'].get('cookie', ''))
    raw = (await fetch_kuaishou(client, account['url']) if account['platform'] == 'kuaishou'
           else await asyncio.wait_for(client.fetch_web_stream_data(account['url']), 40))
    if not isinstance(raw, dict):
        raise RuntimeError('平台未返回直播状态')
    stream = await asyncio.wait_for(client.fetch_stream_url(raw, account['config'].get('quality', 'OD')), 25)
    return {'live': bool(stream.is_live), 'title': stream.title or raw.get('title', ''),
            'url': stream.record_url or stream.flv_url or stream.m3u8_url,
            'comment_allowed': (raw.get('room_auth') or {}).get('Chat') if account['platform'] == 'douyin' else None,
            'metrics': extract_metrics(raw, account['platform']),
            'headers': getattr(client, 'pc_headers', {})}


# The observer reads only displayed chat nodes. It never sends comments or likes.
OBSERVER = r'''({selector, sessionStart}) => {
  if (window.__captureObserver) window.__captureObserver.disconnect();
  window.__captureQueue = [];
  const seen = new WeakMap();
  const read = (node, initial=false) => {
    if (!(node instanceof Element)) return;
    const items = [...(node.matches(selector) ? [node] : []), ...node.querySelectorAll(selector)];
    for (const el of items) {
      if (el.querySelector('.webcast-chatroom__room-message')) continue;
      const content = (el.innerText || el.textContent || '').trim();
      if (!content || seen.get(el) === content) continue;
      seen.set(el, content);
      if (initial) continue; // Existing history has no trustworthy arrival timestamp.
      const username = el.querySelector('[data-e2e="message-owner-name"], [class*="nickname"], [class*="user-name"]');
      const body = el.querySelector('[data-e2e="message-content"], [class*="content"]');
      window.__captureQueue.push({timestamp: Date.now()/1000,
        user: username ? username.textContent.trim() : '',
        text: body ? body.textContent.trim() : content});
      if(window.__captureQueue.length > 10000) window.__captureQueue.shift();
    }
  };
  read(document.body, true);
  window.__captureObserver = new MutationObserver(ms => {
    for(const m of ms) {
      if (m.type === 'characterData') read(m.target.parentElement.closest(selector) || m.target.parentElement);
      else {read(m.target.closest?.(selector) || m.target); for(const n of m.addedNodes) read(n);}
    }
  });
  window.__captureObserver.observe(document.body, {childList:true,subtree:true,characterData:true});
  return document.querySelectorAll(selector).length;
}'''


class RoomBrowser:
    def __init__(self, account, root):
        self.account, self.root = account, Path(root)
        self.context = self.pw = self.page = None
        self.ws_queue = deque(maxlen=10000)
        self.ws_frames = 0
        self.ws_connections = 0
        self.ws_parse_errors = 0
        self.ws_has_chats = False
        self.ws_active = 0
        self.ws_last_frame = None
        self.ws_metrics = {}
        self.metrics_source = 'browser-visible-rounded'
        self.observed_nodes = 0
        self.worker_cdp = None
        self.worker_sessions = set()
        self.worker_sockets = set()
        self.worker_active = set()
        self.worker_command_id = 0
        self.worker_tasks = set()

    def websocket(self, socket):
        platform = self.account['platform']
        if platform == 'douyin' and '/webcast/im/' not in socket.url:
            return
        if platform == 'kuaishou' and '/websocket' not in socket.url:
            return
        if platform not in ('douyin', 'kuaishou'):
            return
        self.ws_connections += 1
        self.ws_active += 1
        socket.on('close', lambda: setattr(self, 'ws_active', max(0, self.ws_active - 1)))
        socket.on('framereceived', self.received)

    def received(self, data):
        platform = self.account['platform']
        self.ws_frames += 1
        self.ws_last_frame = time.time()
        try:
            now = time.time()
            if platform == 'kuaishou':
                feed = decode_feed(data, now)
                rows = feed['comments']
                self.ws_metrics.update({k: number(v) for k, v in feed['metrics'].items() if number(v) is not None})
            else:
                rows = decode_chat_frame(data, now)
            if rows:
                self.ws_has_chats = True
                for row in rows:
                    row['received_monotonic'] = time.monotonic()
                self.ws_queue.extend(rows)
        except (ValueError, TypeError, KeyError, AttributeError, zlib.error):
            self.ws_parse_errors += 1


    def accepts_socket(self, url):
        path = urlparse(url).path
        return ((self.account['platform'] == 'douyin' and '/webcast/im/' in path)
                or (self.account['platform'] == 'kuaishou' and '/websocket' in path))

    async def worker_command(self, session, method, params=None):
        self.worker_command_id += 1
        await self.worker_cdp.send('Target.sendMessageToTarget', {'sessionId': session, 'message': json.dumps({'id': self.worker_command_id, 'method': method, 'params': params or {}})})

    async def attach_worker(self, event):
        session = event['sessionId']
        if event.get('targetInfo', {}).get('type') not in ('worker', 'shared_worker', 'service_worker'):
            await self.worker_command(session, 'Runtime.runIfWaitingForDebugger')
            return
        self.worker_sessions.add(session)
        try:
            await self.worker_command(session, 'Network.enable')
        finally:
            # Always resume the worker, even if Network is unsupported.
            await self.worker_command(session, 'Runtime.runIfWaitingForDebugger')

    def worker_message(self, event):
        message = json.loads(event.get('message', '{}'))
        method, params = message.get('method'), message.get('params', {})
        key = (event['sessionId'], params.get('requestId'))
        if method == 'Network.webSocketCreated' and self.accepts_socket(params.get('url', '')):
            self.worker_sockets.add(key)
        elif key in self.worker_sockets:
            if method == 'Network.webSocketHandshakeResponseReceived' and params.get('response', {}).get('status') == 101:
                if key not in self.worker_active:
                    self.worker_active.add(key); self.ws_connections += 1
            elif method == 'Network.webSocketFrameReceived':
                frame = params.get('response', {})
                if frame.get('opcode') == 2:
                    self.received(base64.b64decode(frame.get('payloadData', '')))
            elif method in ('Network.webSocketClosed', 'Network.webSocketFrameError'):
                self.worker_active.discard(key)

    async def listen_workers(self):
        self.worker_cdp = await self.context.new_cdp_session(self.page)
        def attached(event):
            task = asyncio.create_task(self.attach_worker(event))
            self.worker_tasks.add(task)
            def done(task):
                self.worker_tasks.discard(task)
                if not task.cancelled():
                    task.exception() # Connection closure must not create unhandled task errors.
            task.add_done_callback(done)
        self.worker_cdp.on('Target.attachedToTarget', attached)
        self.worker_cdp.on('Target.receivedMessageFromTarget', self.worker_message)
        self.worker_cdp.on('Target.detachedFromTarget', lambda e: self.worker_active.difference_update({k for k in self.worker_active if k[0] == e.get('sessionId')}))
        await self.worker_cdp.send('Target.setAutoAttach', {'autoAttach': True, 'waitForDebuggerOnStart': True, 'flatten': False})

    async def open(self, login=False, visible=False):
        from playwright.async_api import async_playwright
        self.pw = await async_playwright().start()
        options = {'headless': not (login or visible), 'viewport': {'width': 1280, 'height': 900}}
        if Path('/Applications/Google Chrome.app').exists():
            options['channel'] = 'chrome'
        self.context = await self.pw.chromium.launch_persistent_context(
            str(self.root / 'browser' / self.account['id']), **options)
        cookie = self.account['config'].get('cookie', '')
        if cookie and not login:
            await self.context.clear_cookies()
            cookies = []
            for pair in cookie.split(';'):
                if '=' in pair:
                    k, v = pair.strip().split('=', 1)
                    cookies.append({'name': k, 'value': v, 'url': self.account['url']})
            await self.context.add_cookies(cookies)
        self.page = self.context.pages[0] if self.context.pages else await self.context.new_page()
        self.page.on('websocket', self.websocket)
        await self.listen_workers()
        await self.page.goto(self.account['url'], wait_until='domcontentloaded', timeout=45000)
        return self

    async def observe(self):
        # Chat chunks can load substantially later than the video player.
        if self.account['platform'] == 'douyin':
            try:
                await self.page.wait_for_selector('.webcast-chatroom', state='attached', timeout=20000)
            except Exception:
                pass
        else:
            await self.page.wait_for_timeout(3000)
        selector = self.account['config'].get('comment_selector') or DEFAULT_SELECTORS[self.account['platform']]
        self.observed_nodes = await self.page.evaluate(OBSERVER, {'selector': selector, 'sessionStart': 0})
        return self.observed_nodes

    def connection(self):
        return {'connected': self.ws_active > 0 or bool(self.worker_active),
                'connections': self.ws_connections, 'last_frame': self.ws_last_frame,
                'frames': self.ws_frames, 'parse_errors': self.ws_parse_errors}

    async def drain(self):
        dom = await self.page.evaluate('() => (window.__captureQueue || []).splice(0)')
        if self.account['platform'] in ('douyin', 'kuaishou'):
            rows = list(self.ws_queue)
            self.ws_queue.clear()
            return rows
        return dom

    async def metrics(self):
        # Read only specifically identified counters, never infer counts from chat text.
        values = await self.page.evaluate('''() => {
          const select = selectors => {for (const s of selectors) {const e=document.querySelector(s); if(e) return e.textContent.trim();} return null;};
          return {
            online: select(['[data-e2e="live-room-audience"]', '[class*="watching-count"]', '[class*="watchingCount"]']),
            likes: select(['[data-e2e="live-room-like-count"]', '[class*="like-count"]', '[class*="likeCount"]']),
            views: select(['[class*="total-watching-count"]', '[class*="totalWatchingCount"]'])
          };
        }''')
        result = {}
        for key, value in values.items():
            # Labels can be attached to the exact counter element.
            if value:
                value = re.sub(r'(人正在看|人在线|人观看|累计观看|在线|点赞|人气|热度|人)', '', value).strip()
            result[key] = number(value)
        if self.ws_metrics:
            result.update(self.ws_metrics)
            self.metrics_source = 'browser-websocket-rounded'
        return result

    async def access_issue(self):
        # Read only a platform error surface, never arbitrary viewer comments.
        error = await self.page.evaluate("""() => {
            const r=window.__INITIAL_STATE__?.liveroom;
            const e=r?.playList?.[r.activeIndex||0]?.errorType;
            return e ? JSON.stringify(e) : '';
        }""")
        return access_error(error)

    async def cookie(self):
        cookies = await self.context.cookies([self.account['url']])
        return '; '.join(f"{c['name']}={c['value']}" for c in cookies)

    async def close(self):
        try:
            if self.context:
                await self.context.close()
        finally:
            if self.worker_tasks:
                await asyncio.gather(*list(self.worker_tasks), return_exceptions=True)
            if self.pw:
                await self.pw.stop()
