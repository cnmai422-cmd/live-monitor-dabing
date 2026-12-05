"""Regression for access gates, worker transport and login without stopping video."""
import asyncio
import base64
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from app import validate_config,public_account
from providers import RoomBrowser,fetch_kuaishou,PlatformAccessError
from engine import Engine
from store import Store
from test_protocol_pipeline import packet

class AccessTests(unittest.IsolatedAsyncioTestCase):
    async def test_rate_limit_is_not_retried_as_a_parse_failure(self):
        calls=[]
        async def request(**kwargs):
            calls.append(1)
            return 'window.__INITIAL_STATE__='+json.dumps({'liveroom':{'playList':[{'errorType':{'title':'请求过快，请稍后重试'}}]}})+';'
        client=type('Client',(),{'pc_headers':{},'proxy_addr':None})()
        with patch('streamget.platforms.kuaishou.live_stream.async_req',request):
            with self.assertRaises(PlatformAccessError) as caught:
                await fetch_kuaishou(client,'https://live.kuaishou.com/u/test')
        self.assertEqual(caught.exception.code,'rate_limited')
        self.assertGreaterEqual(caught.exception.retry_after,180)
        self.assertEqual(len(calls),1)

    async def test_login_refresh_keeps_video_and_enabled_state(self):
        paths=[]
        class Browser:
            def __init__(self,account,root):
                paths.append(root);self.context=type('Context',(),{'pages':[1]})()
            async def open(self,login=False):self.login=login
            async def cookie(self):
                self.context.pages=[]
                return 'sessionid=isolated-secret'
            async def close(self):pass
        with tempfile.TemporaryDirectory() as root:
            store=Store(root)
            store.run('INSERT INTO accounts(id,name,platform,url,enabled,status,config,created) VALUES(?,?,?,?,?,?,?,?)',('a','测试','douyin','https://live.douyin.com/12345',1,'recording',json.dumps(validate_config({})),time.time()))
            store.run("INSERT INTO sessions(id,account_id,name,platform,started,status,folder) VALUES('s','a','测试','douyin',?,'recording',?)",(time.time(),root))
            engine=Engine(store);wake=asyncio.Event();engine.comment_wakes['a']=wake
            async def immediate(*a):pass
            with patch('engine.RoomBrowser',Browser),patch('engine.asyncio.sleep',immediate):
                await engine.login_task('a',live=True)
            account=store.account('a')
            self.assertEqual(account['status'],'recording');self.assertEqual(account['enabled'],1)
            self.assertIsNone(store.one('SELECT ended FROM sessions')['ended'])
            self.assertEqual(paths,[Path(root)/'login'])
            self.assertTrue(wake.is_set());self.assertEqual(engine.auth_versions['a'],1)
            self.assertNotIn('isolated-secret',json.dumps(public_account(account)))
            store.db.close()

    async def test_comment_limit_preserves_video_and_waits_before_retry(self):
        class Browser:
            page=None
            def __init__(self,*a):pass
            async def open(self):pass
            async def observe(self):pass
            async def drain(self):return []
            async def close(self):pass
            async def access_issue(self):return PlatformAccessError('rate_limited','平台提示请求过快',180)
            def connection(self):return {'connected':False,'connections':0,'last_frame':None,'frames':0,'parse_errors':0}
        with tempfile.TemporaryDirectory() as root:
            store=Store(root);engine=Engine(store)
            store.run("INSERT INTO sessions(id,account_id,name,platform,started,status,folder) VALUES('s','a','测试','kuaishou',?,'recording',?)",(time.time(),root))
            a={'id':'a','platform':'kuaishou','config':{'comments':True,'interval':10}}
            delays=[]
            async def immediate(*a):pass
            async def stop_wait(coro,timeout):
                delays.append(timeout);coro.close();raise asyncio.CancelledError()
            with patch('engine.RoomBrowser',Browser),patch('engine.asyncio.sleep',immediate),patch('engine.asyncio.wait_for',stop_wait):
                with self.assertRaises(asyncio.CancelledError):await engine.comments(a,'s')
            s=store.one('SELECT * FROM sessions')
            self.assertEqual(s['status'],'recording');self.assertIsNone(s['ended'])
            self.assertEqual(s['comment_status'],'rate_limited');self.assertGreater(s['comment_retry_at'],time.time()+170)
            self.assertEqual(delays,[180]);store.db.close()

class WorkerTests(unittest.TestCase):
    def test_worker_handshake_frames_and_close(self):
        b=RoomBrowser({'platform':'kuaishou'},'/tmp/unused-worker-test')
        def event(method,params):b.worker_message({'sessionId':'worker','message':json.dumps({'method':method,'params':{'requestId':'ws',**params}})})
        event('Network.webSocketCreated',{'url':'wss://live-ws.kuaishou.com/websocket'})
        self.assertFalse(b.connection()['connected'])
        event('Network.webSocketHandshakeResponseReceived',{'response':{'status':101}})
        event('Network.webSocketHandshakeResponseReceived',{'response':{'status':101}})
        self.assertEqual(b.connection()['connections'],1)
        event('Network.webSocketFrameReceived',{'response':{'opcode':2,'payloadData':base64.b64encode(packet('kuaishou',1)).decode()}})
        self.assertTrue(b.connection()['connected']);self.assertEqual(len(b.ws_queue),1)
        self.assertEqual(b.ws_metrics,{'online':17,'likes':0})
        event('Network.webSocketClosed',{})
        self.assertFalse(b.connection()['connected'])

if __name__=='__main__':unittest.main(verbosity=2)
