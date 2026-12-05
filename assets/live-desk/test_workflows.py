"""Control-plane and complete-history tests using disposable workspaces."""
import asyncio
import json
import tempfile
import threading
import time
import unittest
import urllib.request
import urllib.error
import urllib.parse
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from app import make_handler, validate_config
from engine import Engine
from store import Store


class ControlTests(unittest.TestCase):
    def test_atomic_stop_duplicates_and_full_history(self):
        class FakeEngine:
            def __init__(self): self.cancelled=[]
            def cancel(self, aid): self.cancelled.append(aid)
        with tempfile.TemporaryDirectory() as root:
            store, engine = Store(root), FakeEngine()
            server = ThreadingHTTPServer(('127.0.0.1', 0), lambda *a: None)
            server.RequestHandlerClass=make_handler(store,engine,'test-token',server.server_port)
            threading.Thread(target=server.serve_forever,daemon=True).start()
            base=f'http://127.0.0.1:{server.server_port}'
            def post(path,data):
                r=urllib.request.Request(base+path,data=json.dumps(data).encode(),headers={'Content-Type':'application/json','X-CSRF-Token':'test-token'})
                return json.load(urllib.request.urlopen(r))
            try:
                payload={'name':'测试直播间','platform':'douyin','url':'https://live.douyin.com/12345','config':{}}
                aid=post('/api/accounts',payload)['id']
                with self.assertRaises(urllib.error.HTTPError) as duplicate:post('/api/accounts',payload)
                self.assertEqual(duplicate.exception.code,400)
                post(f'/api/accounts/{aid}/start',{})
                # Simulate a legacy duplicate already present before this release.
                store.run('INSERT INTO accounts(id,name,platform,url,config,created) VALUES(?,?,?,?,?,?)',('legacy','旧重复','douyin',payload['url'],json.dumps(validate_config({})),1))
                with self.assertRaises(urllib.error.HTTPError):post('/api/accounts/legacy/start',{})
                result=post('/api/monitoring/pause-all',{})
                self.assertEqual(result['disabled_accounts'],1)
                self.assertEqual(store.one('SELECT COUNT(*) AS n FROM accounts WHERE enabled=1')['n'],0)
                self.assertCountEqual(engine.cancelled,[aid,'legacy'])
                for i in range(105):
                    store.run('INSERT INTO sessions(id,account_id,name,platform,started,ended,status,folder) VALUES(?,?,?,?,?,?,?,?)',
                              (str(i),aid,'主播%' if i==0 else '主播'+str(i),'douyin',i,i+1,'finished',root))
                def get(path):return json.load(urllib.request.urlopen(base+path))
                page=get('/api/library?page=5&limit=20')
                self.assertEqual(page['total'],105);self.assertEqual(len(page['sessions']),5)
                self.assertEqual(get('/api/library?q=%25')['total'],1)
                self.assertEqual(get('/api/library?q='+urllib.parse.quote('主播104'))['sessions'][0]['id'],'104')
            finally:
                server.shutdown();server.server_close();store.db.close()

    def test_dashboard_upgrade_stops_legacy_engine_without_restart(self):
        from dashboard import attached_handler
        with tempfile.TemporaryDirectory() as root:
            store=Store(root);engine=Engine(store)
            store.run('INSERT INTO accounts(id,name,platform,url,enabled,config,created) VALUES(?,?,?,?,?,?,?)',
                ('demo','旧引擎兼容验收','demo','demo://local',1,json.dumps(validate_config({})),time.time()))
            upstream=ThreadingHTTPServer(('127.0.0.1',0),lambda *a:None)
            parent=make_handler(store,engine,'legacy-token',upstream.server_port)
            class Legacy(parent):
                def reply(self,data,*args,**kwargs):
                    if isinstance(data,dict) and 'version' in data:data['version']='1.2.0'
                    return super().reply(data,*args,**kwargs)
                def post(self,data):
                    if self.path=='/api/monitoring/pause-all':return self.reply({'error':'地址不存在'},404)
                    return super().post(data)
            upstream.RequestHandlerClass=Legacy
            threading.Thread(target=upstream.serve_forever,daemon=True).start();engine.start()
            proxy=ThreadingHTTPServer(('127.0.0.1',0),lambda *a:None)
            proxy.RequestHandlerClass=attached_handler(f'http://127.0.0.1:{upstream.server_port}',proxy.server_port)
            threading.Thread(target=proxy.serve_forever,daemon=True).start()
            try:
                for _ in range(80):
                    session=store.one('SELECT * FROM sessions')
                    if session and session['media_started']:break
                    time.sleep(.1)
                self.assertTrue(session and session['media_started'])
                base=f'http://127.0.0.1:{proxy.server_port}'
                html=urllib.request.urlopen(base).read().decode()
                import re
                token=re.search(r'name="csrf-token" content="([^"]+)"',html)[1]
                request=urllib.request.Request(base+'/api/monitoring/pause-all',data=b'{}',headers={'X-CSRF-Token':token,'Content-Type':'application/json'})
                result=json.load(urllib.request.urlopen(request))
                self.assertEqual(result['disabled_accounts'],1)
                for _ in range(80):
                    session=store.one('SELECT * FROM sessions')
                    if session['ended']:break
                    time.sleep(.1)
                self.assertEqual(session['status'],'stopped')
                self.assertTrue(session['ended'])
            finally:
                engine.close();proxy.shutdown();proxy.server_close();upstream.shutdown();upstream.server_close();store.db.close()

    def test_check_now_wakes_long_interval_without_starting_a_recording(self):
        with tempfile.TemporaryDirectory() as root:
            store=Store(root);config=validate_config({'interval':3600})
            store.run('INSERT INTO accounts(id,name,platform,url,enabled,config,created) VALUES(?,?,?,?,?,?,?)',
                      ('a','检测验收','douyin','https://live.douyin.com/12345',1,json.dumps(config),time.time()))
            engine=Engine(store);checks=[]
            async def offline(account):
                checks.append(time.monotonic());return {'live':False}
            with patch('engine.resolve',offline):
                engine.start()
                try:
                    for _ in range(60):
                        if checks:break
                        time.sleep(.05)
                    self.assertEqual(len(checks),1)
                    engine.check_now('a')
                    for _ in range(60):
                        if len(checks)>1:break
                        time.sleep(.05)
                    self.assertEqual(len(checks),2)
                    self.assertLess(checks[1]-checks[0],2)
                    self.assertEqual(store.one('SELECT COUNT(*) AS n FROM sessions')['n'],0)
                finally:engine.close()
            store.db.close()


if __name__=='__main__':unittest.main(verbosity=2)
