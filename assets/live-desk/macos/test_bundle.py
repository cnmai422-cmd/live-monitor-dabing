"""Verify the embedded runtime and actual recording without touching user data."""
import json
import os
import re
import subprocess
import tempfile
import time
import io
import zipfile
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
APP = BASE / 'dist/直播采集台.app'
RESOURCES = APP / 'Contents/Resources'


def main():
    env = dict(os.environ, PYTHONHOME=str(RESOURCES / 'runtime'),
               PYTHONPATH=str(RESOURCES / 'packages'), PYTHONNOUSERSITE='1', PYTHONDONTWRITEBYTECODE='1')
    python = RESOURCES / 'runtime/bin/python3.12'
    result = subprocess.run([str(python), '-c',
        'import sys;sys.path.insert(0,".");import providers,streamget;h=providers.health();assert h["streamget"] and h["ffmpeg"] and h["playwright"] and h["node"];print(h)'],
        cwd=RESOURCES / 'engine', env=env, check=True, capture_output=True, text=True)
    print('包内依赖:', result.stdout.strip(), flush=True)
    with tempfile.TemporaryDirectory(prefix='live-desk-bundle-') as root:
        proc = subprocess.Popen([str(python), str(RESOURCES / 'engine/app.py'), '--data', root,
            '--port', '8892', '--no-open'], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        try:
            base = 'http://127.0.0.1:8892'
            for _ in range(50):
                try:
                    html = urllib.request.urlopen(base, timeout=1).read().decode()
                    break
                except OSError:
                    if proc.poll() is not None:
                        raise RuntimeError(proc.stderr.read().decode())
                    time.sleep(.2)
            else:
                raise RuntimeError('测试后台启动超时')
            token = re.search(r'name="csrf-token" content="([^"]+)"', html)[1]
            def post(path, data):
                request = urllib.request.Request(base + path, data=json.dumps(data).encode(), method='POST',
                    headers={'Content-Type': 'application/json', 'X-CSRF-Token': token})
                with urllib.request.urlopen(request, timeout=10) as response:
                    return json.load(response)
            def state():
                with urllib.request.urlopen(base + '/api/state', timeout=5) as response:
                    return json.load(response)
            aid = post('/api/accounts', {'platform': 'demo', 'name': 'App 包内录制验证',
                'config': {'interval': 10, 'segment_minutes': 1, 'comments': True}})['id']
            post(f'/api/accounts/{aid}/start', {})
            for _ in range(40):
                data = state()
                if data['sessions'] and data['sessions'][0]['comment_count'] > 0 and data['sessions'][0]['bytes'] > 1000:
                    break
                time.sleep(.3)
            else:
                raise AssertionError(data)
            sid = data['sessions'][0]['id']
            passive = subprocess.run([str(APP / 'Contents/MacOS/LiveDesk'), '--self-test', '--self-test-url', base],
                capture_output=True, text=True, timeout=50)
            assert passive.returncode == 0, passive.stdout + passive.stderr
            assert not state()['sessions'][0]['ended'], '关闭 App 不应停止后台录制'
            print('包内原生页面与关闭后持续录制:', passive.stdout.strip(), flush=True)
            native = subprocess.run([str(APP / 'Contents/MacOS/LiveDesk'), '--self-test', '--self-test-url', base,
                '--self-test-stop-all'], capture_output=True, text=True, timeout=50)
            assert native.returncode == 0, native.stdout + native.stderr
            print('包内原生停止全部:', native.stdout.strip(), flush=True)
            for _ in range(50):
                session = state()['sessions'][0]
                if session['ended']:
                    break
                time.sleep(.3)
            assert session['status'] == 'stopped', session
            folder = Path(session['folder'])
            for name in ('session.json', 'comments.csv', 'metrics.csv', 'segments.csv', 'timeline.json', 'ai-alignment.zip'):
                assert (folder / name).exists(), name
            with urllib.request.urlopen(base + f'/api/sessions/{sid}/export?type=comments') as response:
                assert '本地测试评论' in response.read().decode('utf-8-sig')
            with urllib.request.urlopen(base + f'/api/sessions/{sid}/ai-bundle') as response:
                with zipfile.ZipFile(io.BytesIO(response.read())) as z:
                    manifest = json.loads(z.read('manifest.json'))
                    assert manifest['timing']['clock_quality'] == 'ffmpeg_progress_estimate'
                    rows = [json.loads(line) for line in z.read('comments.jsonl').decode().splitlines()]
                    assert rows and rows[0]['segment_name'] and rows[0]['received_at_utc'].endswith('Z')
            print('PASS: 包内 Python/Node/FFmpeg、独立测试后台、带声音录像、评论、停止归档与 CSV 导出', flush=True)
        finally:
            proc.terminate()
            proc.wait(timeout=30)


if __name__ == '__main__':
    main()
