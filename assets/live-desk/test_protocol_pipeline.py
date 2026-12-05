"""Browser WS -> protocol decoder -> live recording -> DB -> aligned export.

This is a LOCAL fixture, not a claim that platform authentication was tested.
No configured live-room account, Cookie, or user recording is used.
"""
import asyncio
import base64
import hashlib
import io
import json
import os
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from app import validate_config
from engine import Engine
from providers import ffmpeg_path
from store import Store
from test_messages import blob,integer


def packet(platform,index):
    if platform=='douyin':
        user=blob(3,'本地测试观众')
        message=blob(1,'WebcastChatMessage')+blob(2,blob(2,user)+blob(3,f'隔离弹幕 {index}'))+integer(3,index+100)
        return blob(7,'pb')+blob(8,blob(1,message))
    feed=blob(1,'17')+blob(2,'0')+blob(5,blob(1,str(index+100))+blob(2,blob(2,'本地测试观众'))+blob(3,f'隔离弹幕 {index}')+integer(7,1))
    return integer(1,310)+integer(2,1)+blob(3,feed)


def fixture_handler(platform,video,worker=False):
    class Fixture(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            if self.headers.get('Upgrade','').lower()=='websocket':
                accept=base64.b64encode(hashlib.sha1((self.headers['Sec-WebSocket-Key']+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
                self.send_response(101);self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',accept);self.end_headers()
                try:
                    for i in range(60):
                        data=packet(platform,i//2) # Repeated IDs deliberately test deduplication.
                        header=b'\x82'+(bytes([len(data)]) if len(data)<126 else b'\x7e'+struct.pack('!H',len(data)))
                        self.wfile.write(header+data);self.wfile.flush();time.sleep(.2)
                except (OSError,ConnectionError):pass
                return
            if self.path=='/stream.ts':
                self.send_response(200);self.send_header('Content-Type','video/mp2t');self.send_header('Content-Length',str(video.stat().st_size));self.end_headers()
                try:
                    with video.open('rb') as f:
                        while chunk:=f.read(8192):
                            self.wfile.write(chunk);self.wfile.flush();time.sleep(.04)
                except (OSError,ConnectionError):pass
                return
            ws='/webcast/im/push/v2/' if platform=='douyin' else '/websocket'
            socket_code=f"const socket=new WebSocket('ws://127.0.0.1:{self.server.server_port}{ws}');socket.binaryType='arraybuffer';"
            script=("new Worker(URL.createObjectURL(new Blob(["+json.dumps(socket_code)+"],{type:'application/javascript'})))" if worker else socket_code)
            html=f'<!doctype html><html><body><div class="webcast-chatroom"></div><script>{script}</script></body></html>'.encode()
            self.send_response(200);self.send_header('Content-Type','text/html; charset=utf-8');self.send_header('Content-Length',str(len(html)));self.end_headers();self.wfile.write(html)
    return Fixture


class ProtocolPipelineTests(unittest.IsolatedAsyncioTestCase):
    async def pipeline(self,platform,worker=False):
        with tempfile.TemporaryDirectory() as root:
            folder=Path(root);video=folder/'source.ts'
            subprocess.run([ffmpeg_path(),'-hide_banner','-loglevel','error','-y','-f','lavfi','-i','testsrc2=size=320x180:rate=25',
                '-f','lavfi','-i','sine=frequency=440:sample_rate=44100','-t','45','-c:v','libx264','-preset','ultrafast','-g','25','-c:a','aac','-f','mpegts',str(video)],check=True)
            server=ThreadingHTTPServer(('127.0.0.1',0),fixture_handler(platform,video,worker));server.daemon_threads=True
            threading.Thread(target=server.serve_forever,daemon=True).start()
            store=Store(folder/'capture');engine=Engine(store)
            config=validate_config({'interval':10,'segment_minutes':1,'comments':True})
            a={'id':'isolated-'+platform,'platform':platform,'name':'本地协议链路验收（非平台实播）','url':f'http://127.0.0.1:{server.server_port}/','config':config}
            info={'live':True,'title':'隔离协议测试，非平台直播','url':a['url']+'stream.ts','headers':{},'comment_allowed':True,
                  'metrics':{'online':17,'likes':0,'views':200}}
            async def resolve(_):return info
            task=None
            try:
                with patch('engine.resolve',resolve):
                    task=asyncio.create_task(engine.record(a,info))
                    for _ in range(160):
                        await asyncio.sleep(.1)
                        if task.done():task.result()
                        s=store.one('SELECT * FROM sessions')
                        count=store.one('SELECT COUNT(*) AS n FROM comments')['n']
                        if s and s['media_started'] is not None and count>=2:break
                    else:raise AssertionError('隔离网络链路未接收到视频与弹幕')
                    task.cancel();await asyncio.gather(task,return_exceptions=True)
                s=store.one('SELECT * FROM sessions');self.assertEqual(s['status'],'stopped',s)
                rows=store.rows('SELECT * FROM comments')
                self.assertGreaterEqual(len(rows),2)
                self.assertEqual(len({r['message_id'] for r in rows}),len(rows))
                self.assertTrue(all(r['offset_ms'] is not None for r in rows))
                self.assertTrue(all('websocket' in r['source'] for r in rows))
                self.assertGreater(s['comment_connections'],0)
                self.assertTrue(store.one('SELECT id FROM metrics WHERE online=17 AND likes=0 AND views=200'))
                with zipfile.ZipFile(Path(s['folder'])/'ai-alignment.zip') as z:
                    manifest=json.loads(z.read('manifest.json'))
                    self.assertEqual(manifest['platform'],platform)
                    self.assertEqual(manifest['timing']['comment_count'],len(rows))
                recorded=next(Path(s['folder']).glob('*.ts'))
                decoded=subprocess.run([ffmpeg_path(),'-v','error','-i',str(recorded),'-t','1','-f','null','-'],capture_output=True,timeout=20)
                self.assertEqual(decoded.returncode,0,decoded.stderr)
                if os.environ.get('LIVE_DESK_QA_EVIDENCE'):
                    evidence=Path(os.environ['LIVE_DESK_QA_EVIDENCE'])/(('local-worker-' if worker else 'local-protocol-')+platform)
                    shutil.copytree(s['folder'],evidence,dirs_exist_ok=True)
            finally:
                if task and not task.done():task.cancel();await asyncio.gather(task,return_exceptions=True)
                server.shutdown();server.server_close();store.db.close()

    async def test_douyin_browser_to_recording_and_export(self):await self.pipeline('douyin')
    async def test_kuaishou_browser_to_recording_and_export(self):await self.pipeline('kuaishou')
    async def test_douyin_worker_to_recording_and_export(self):await self.pipeline('douyin',True)
    async def test_kuaishou_worker_to_recording_and_export(self):await self.pipeline('kuaishou',True)


if __name__=='__main__':unittest.main(verbosity=2)
