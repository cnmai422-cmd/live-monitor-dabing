import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path

from app import public_account, validate_config
from engine import Engine, csv_bytes
from providers import extract_metrics, ffmpeg_path, number, validate_url, kuaishou_state
from store import Store


class ValidationTests(unittest.TestCase):
    def test_platform_url_validation(self):
        self.assertEqual(validate_url('douyin', 'https://live.douyin.com/12345?from=share'), 'https://live.douyin.com/12345')
        self.assertEqual(validate_url('kuaishou', 'https://live.kuaishou.com/u/abc_123'), 'https://live.kuaishou.com/u/abc_123')
        for url in ['http://127.0.0.1/123', 'https://live.douyin.com.evil.test/123', 'https://live.douyin.com@evil.test/123', 'https://live.douyin.com:123/1', 'https://live.douyin.com/user', 'file:///tmp/a']:
            with self.assertRaises(ValueError):
                validate_url('douyin', url)

    def test_unknown_metrics_are_null(self):
        self.assertEqual(extract_metrics({}, 'douyin'), dict(online=None, likes=None, views=None))
        self.assertEqual(number('1.2万'), 12000)
        self.assertIsNone(number('当前有很多人'))
        self.assertEqual(extract_metrics({'user_count': 20, 'like_count': 100, 'stats': {'total_user': 80}}, 'douyin'), dict(online=20, likes=100, views=80))
        self.assertEqual(extract_metrics({'user_count_str': '54', 'like_count': 17394, 'stats': {'total_user_str': '6622'}}, 'douyin'), dict(online=54, likes=17394, views=6622))

    def test_kuaishou_complete_state_and_counters(self):
        room={'author':{'name':'测试'},'liveStream':{'playUrls':{'h264':{'adaptationSet':{'representation':[{'url':'https://example.com/live.flv','bitrate':800}]}}}},'gameInfo':{'title':'嵌套字段'},'displayWatchingCount':'1.2万','displayLikeCount':'0'}
        html='<script>window.__INITIAL_STATE__ = '+json.dumps({'liveroom':{'playList':[room]},'optional':None,'label':'undefined'}) .replace('\"optional\": null','\"optional\": undefined')+';anything();</script>'
        raw=kuaishou_state(html,'https://live.kuaishou.com/u/test')
        self.assertTrue(raw['is_live'])
        self.assertEqual(extract_metrics(raw,'kuaishou'),{'online':12000,'likes':0,'views':None})
        with self.assertRaises(RuntimeError):kuaishou_state('<html>登录</html>','https://live.kuaishou.com/u/test')

    def test_cookie_not_exposed(self):
        a = public_account({'id': 'abc', 'config': json.dumps({'cookie': 'secret=123', 'interval': 30})})
        self.assertNotIn('secret', json.dumps(a))
        self.assertTrue(a['config']['has_cookie'])
        with self.assertRaises(ValueError):
            validate_config({'cookie': 'abc\r\nInjected: yes'})

    def test_csv_formula_injection_and_unicode(self):
        content = csv_bytes([{'user': '=1+1', 'text': '你好,世界\n下一行'}], ['user', 'text']).decode('utf-8-sig')
        self.assertIn("'=1+1", content)
        self.assertIn('你好,世界\n下一行', content)

    def test_restart_marks_incomplete_session(self):
        with tempfile.TemporaryDirectory() as root:
            s = Store(root)
            s.run("INSERT INTO sessions(id,account_id,name,platform,started,status,folder) VALUES('s','a','test','demo',1,'recording','x')")
            s.db.close()
            s = Store(root)
            self.assertEqual(s.one('SELECT status FROM sessions')['status'], 'interrupted')
            s.db.close()

    def test_platform_disables_comments_without_stopping_video(self):
        with tempfile.TemporaryDirectory() as root:
            s = Store(root)
            s.run("INSERT INTO sessions(id,account_id,name,platform,started,status,folder) VALUES('s','a','test','douyin',1,'recording','x')")
            e = Engine(s)
            a = {'id': 'a', 'config': {'comments': True}}
            e.comment_permission('s', a, {'comment_allowed': False})
            e.comment_permission('s', a, {'comment_allowed': False})
            row = s.one('SELECT * FROM sessions')
            self.assertEqual(row['comment_status'], 'disabled')
            self.assertEqual(row['status'], 'recording')
            self.assertEqual(len(s.rows('SELECT * FROM events')), 1)
            e.comment_permission('s', a, {'comment_allowed': True})
            self.assertEqual(s.one('SELECT * FROM sessions')['comment_status'], 'connecting')
            s.db.close()


class RecordingTests(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(ffmpeg_path(), 'FFmpeg required')
    async def test_real_recording_pause_and_exports(self):
        with tempfile.TemporaryDirectory() as root:
            store = Store(root)
            config = validate_config({'interval': 10, 'segment_minutes': 1, 'comments': True})
            store.run('INSERT INTO accounts(id,name,platform,url,enabled,config,created) VALUES(?,?,?,?,?,?,?)',
                      ('demo', '本地测试', 'demo', 'demo://local', 1, json.dumps(config), time.time()))
            engine = Engine(store)
            from providers import resolve
            a = store.account('demo')
            task = asyncio.create_task(engine.record(a, await resolve(a)))
            await asyncio.sleep(7)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            session = store.one('SELECT * FROM sessions')
            self.assertEqual(session['status'], 'stopped')
            self.assertIsNotNone(session['media_started'])
            folder = Path(session['folder'])
            self.assertGreater(sum(f.stat().st_size for f in folder.glob('*.ts')), 1000)
            import subprocess
            decoded = subprocess.run([ffmpeg_path(), '-v', 'error', '-i', str(next(folder.glob('*.ts'))), '-f', 'null', '-'], capture_output=True, timeout=20)
            self.assertEqual(decoded.returncode, 0, decoded.stderr.decode(errors='replace'))
            self.assertTrue((folder / 'segments.csv').exists())
            self.assertTrue((folder / 'comments.csv').exists())
            self.assertTrue((folder / 'metrics.csv').exists())
            self.assertTrue(json.loads((folder / 'session.json').read_text())['demo'])
            comments = store.rows('SELECT * FROM comments')
            self.assertGreaterEqual(len(comments), 1)
            self.assertGreater(comments[0]['offset_ms'], 1000)
            self.assertEqual(comments[0]['source'], 'demo')
            store.db.close()


if __name__ == '__main__':
    unittest.main(verbosity=2)
