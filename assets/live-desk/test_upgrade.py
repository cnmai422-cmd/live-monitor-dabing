import asyncio
import gzip
import io
import json
import tempfile
import threading
import unittest
import urllib.request
import urllib.error
import zipfile
from pathlib import Path
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from app import make_handler
from engine import Engine, csv_bytes
from kuaishou_messages import decode_feed
from providers import extract_metrics, number, RoomBrowser
from store import Store
from timeline import aligned_row, segment_map, package_data
from test_messages import blob, integer


class UpgradeTests(unittest.TestCase):
    def test_kuaishou_feed_filters_non_chat_and_supports_compression(self):
        user = blob(1, 'user-id') + blob(2, '观众甲')
        comment = blob(1, 'chat-id') + blob(2, user) + blob(3, '这句说得好') + integer(7, 1)
        hidden = blob(1, 'hidden') + blob(2, user) + blob(3, '隐藏消息') + integer(7, 2)
        payload = blob(1, '1.2万') + blob(2, '0') + blob(5, comment) + blob(5, hidden) + blob(11, blob(4, '系统提示'))
        for compression in (1, 2):
            data = gzip.compress(payload) if compression == 2 else payload
            feed = decode_feed(integer(1, 310) + integer(2, compression) + blob(3, data), 123.5)
            self.assertEqual(feed['metrics'], {'online': '1.2万', 'likes': '0'})
            self.assertEqual(len(feed['comments']), 1)
            self.assertEqual(feed['comments'][0]['user'], '观众甲')
            self.assertEqual(feed['comments'][0]['timestamp'], 123.5)
            self.assertEqual(feed['comments'][0]['message_id'], 'chat-id')
        self.assertEqual(decode_feed(integer(1, 101))['comments'], [])
        with self.assertRaises(ValueError):
            decode_feed(integer(1, 310) + integer(2, 3) + blob(3, b'secret'))

    def test_explicit_counters_and_zero_are_preserved(self):
        self.assertEqual(extract_metrics({'liveStream': {'displayWatchingCount': '1.2万', 'displayLikeCount': '0'}}, 'kuaishou'),
                         {'online': 12000, 'likes': 0, 'views': None})
        for value in (float('inf'), float('nan'), -1):
            self.assertIsNone(number(value))

    def fixture(self, root):
        folder = Path(root)
        (folder / 'segments.csv').write_text('part-00000.ts,0,60\npart-00001.ts,60,120\n../private.ts,120,180\nbroken\n')
        return {'id': 's', 'name': '测试场次', 'platform': 'douyin', 'started': 1000, 'media_started': 1000,
                'ended': 1120, 'folder': root, 'alignment_ms': 0, 'clock_quality': 'ffmpeg_progress_estimate'}

    def test_segment_boundaries_missing_clock_and_calibration(self):
        with tempfile.TemporaryDirectory() as root:
            s = self.fixture(root)
            segments = segment_map(s)
            self.assertEqual(len(segments), 2)
            row = {'timestamp': 1060, 'offset_ms': 60000, 'user': '观众', 'text': '弹幕'}
            value = aligned_row(row, s, segments)
            self.assertEqual((value['segment_name'], value['segment_offset_ms']), ('part-00001.ts', 0))
            s['alignment_ms'] = -1000
            self.assertEqual(aligned_row(row, s, segments)['segment_offset_ms'], 59000)
            self.assertEqual(row['offset_ms'], 60000)
            self.assertEqual(aligned_row({**row, 'offset_ms': None}, s, segments)['match_status'], 'missing_clock')
            self.assertEqual(aligned_row({**row, 'offset_ms': 100}, s, segments)['match_status'], 'before_recording')
            self.assertIsNone(aligned_row({**row, 'offset_ms': 125000}, s, segments)['segment_name'])

    def test_ai_package_has_absolute_time_and_no_video_or_login_data(self):
        with tempfile.TemporaryDirectory() as root:
            s = self.fixture(root)
            s['cookie'] = 'never-export-this'
            comments = [{'timestamp': 1061, 'offset_ms': 61000, 'user': '=SUM(1)', 'text': '你好', 'source': 'browser-websocket'}]
            metrics = [{'timestamp': 1062, 'offset_ms': 62000, 'online': None, 'likes': 0, 'views': 300, 'source': 'platform-response'}]
            archive, mapping, _, _ = package_data(s, comments, metrics, csv_bytes)
            self.assertEqual(mapping['matched_comments'], 1)
            with zipfile.ZipFile(io.BytesIO(archive)) as z:
                manifest = json.loads(z.read('manifest.json'))
                self.assertFalse(manifest['videos_included'])
                self.assertNotIn('never-export-this', z.read('manifest.json').decode())
                self.assertIn('Z', json.loads(z.read('comments.jsonl'))['received_at_utc'])
                self.assertEqual(json.loads(z.read('comments.jsonl'))['segment_offset_ms'], 1000)
                self.assertIsNone(json.loads(z.read('metrics.jsonl'))['online'])
                self.assertEqual(json.loads(z.read('metrics.jsonl'))['likes'], 0)
                self.assertIn("'=SUM(1)", z.read('comments.csv').decode('utf-8-sig'))
                self.assertFalse(any(n.endswith('.ts') for n in z.namelist()))

    def test_http_calibration_and_full_bundle(self):
        with tempfile.TemporaryDirectory() as root:
            store = Store(root)
            s = self.fixture(root)
            store.run('INSERT INTO sessions(id,account_id,name,platform,started,media_started,ended,status,folder) VALUES(?,?,?,?,?,?,?,?,?)',
                      ('s', 'a', s['name'], 'douyin', 1000, 1000, 1120, 'finished', root))
            for i in range(501):
                store.add_comment('s', {'timestamp': 1061, 'user': '观众', 'text': str(i), 'source': 'test', 'message_id': str(i)}, 61000)
            server = ThreadingHTTPServer(('127.0.0.1', 0), lambda *a: None)
            server.RequestHandlerClass = make_handler(store, Engine(store), 'token', server.server_port)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            base = f'http://127.0.0.1:{server.server_port}'
            try:
                with urllib.request.urlopen(base + '/api/sessions/s') as r:
                    data = json.load(r)
                self.assertEqual(len(data['comments']), 500)
                self.assertEqual(data['comment_summary']['total'], 501)
                req = urllib.request.Request(base + '/api/sessions/s/alignment', data=b'{"alignment_ms":1000}',
                                             headers={'Content-Type': 'application/json', 'X-CSRF-Token': 'token'})
                self.assertTrue(json.load(urllib.request.urlopen(req))['ok'])
                with urllib.request.urlopen(base + '/api/sessions/s/ai-bundle') as r:
                    with zipfile.ZipFile(io.BytesIO(r.read())) as z:
                        rows = [json.loads(line) for line in z.read('comments.jsonl').decode().splitlines()]
                self.assertEqual(len(rows), 501)
                self.assertEqual(rows[0]['recording_offset_ms'], 62000)
                self.assertEqual(rows[0]['offset_ms'], 61000)
                req = urllib.request.Request(base + '/api/sessions/s/alignment', data=b'{"alignment_ms":999999999}',
                                             headers={'Content-Type': 'application/json', 'X-CSRF-Token': 'token'})
                with self.assertRaises(urllib.error.HTTPError):
                    urllib.request.urlopen(req)
            finally:
                server.shutdown(); server.server_close(); store.db.close()


class ClockAndConnectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_first_progress_backfills_pending_timestamps(self):
        with tempfile.TemporaryDirectory() as root:
            store = Store(root)
            store.run("INSERT INTO sessions(id,account_id,name,platform,started,status,folder) VALUES('s','a','x','douyin',98,'recording',?)", (root,))
            engine = Engine(store)
            engine.save_comment('s', {'timestamp': 100.2, 'text': '首帧之前已接收', 'user': '观众'})
            reader = asyncio.StreamReader();reader.feed_data(b'out_time_us=1000000\n');reader.feed_eof()
            process = type('Process', (), {'stdout': reader})()
            with patch('engine.time.time', return_value=100), patch('engine.time.monotonic', return_value=50):
                await engine.progress(process, 's')
            self.assertEqual(store.one('SELECT offset_ms FROM comments')['offset_ms'], 1200)
            self.assertEqual(engine.offset('s', 999999, 51), 2000)
            self.assertEqual(engine.offset('s', 98), -1000)
            store.db.close()

    async def test_no_websocket_is_not_reported_as_waiting_for_comments(self):
        class Browser:
            page = None
            metrics_source = 'test'
            def __init__(self, *a): pass
            async def open(self): pass
            async def observe(self): return 0
            async def drain(self): return []
            async def metrics(self): return {}
            async def close(self): pass
            def connection(self): return {'connected': False, 'connections': 0, 'last_frame': None, 'frames': 0, 'parse_errors': 0}
        with tempfile.TemporaryDirectory() as root:
            store = Store(root)
            store.run("INSERT INTO sessions(id,account_id,name,platform,started,status,folder) VALUES('s','a','x','douyin',1,'recording',?)", (root,))
            engine = Engine(store)
            task = None
            ticks = 0
            async def stop_after_tick(*args):
                nonlocal ticks
                ticks += 1
                if ticks > 1:
                    raise asyncio.CancelledError()
            with patch('engine.RoomBrowser', Browser), patch('engine.asyncio.sleep', stop_after_tick):
                with self.assertRaises(asyncio.CancelledError):
                    await engine.comments({'id': 'a', 'platform': 'douyin', 'config': {'comments': True, 'interval': 10}}, 's')
            self.assertEqual(store.one('SELECT comment_status FROM sessions')['comment_status'], 'connecting')
            store.db.close()


if __name__ == '__main__':
    unittest.main(verbosity=2)
