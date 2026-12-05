"""Manage the local macOS services without opening browser windows."""
import argparse
import json
import os
import plistlib
import subprocess
import time
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent
DATA = Path(os.environ.get('LIVE_DESK_DATA_DIR', str(BASE / 'data')))
PYTHON = Path(os.environ.get('LIVE_DESK_PYTHON', str(BASE / '.venv/bin/python')))
DOMAIN = 'gui/' + str(os.getuid())


def state(port=8876):
    try:
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/api/state', timeout=3) as response:
            return json.load(response)
    except (OSError, ValueError):
        return None


def start():
    folder = DATA / 'service' if os.environ.get('LIVE_DESK_DATA_DIR') else BASE / 'service'
    logs = DATA / 'logs'
    folder.mkdir(parents=True, exist_ok=True)
    logs.mkdir(parents=True, exist_ok=True)
    for suffix, script, args, port in (
        ('backend', 'app.py', ['--port', '8876', '--no-open', '--data', str(DATA)], 8876),
        ('dashboard', 'dashboard.py', ['--port', '8878', '--upstream-port', '8876'], 8878),
    ):
        label = 'local.livedesk.' + suffix
        spec = {'Label': label,
                'ProgramArguments': [str(PYTHON), '-u', str(BASE / script), *args],
                'WorkingDirectory': str(BASE), 'RunAtLoad': True,
                'KeepAlive': {'SuccessfulExit': False}, 'ThrottleInterval': 10, 'ExitTimeOut': 45,
                'StandardOutPath': str(logs / (suffix + '.log')),
                'StandardErrorPath': str(logs / (suffix + '.error.log')),
                'EnvironmentVariables': {'PYTHONUNBUFFERED': '1', 'PYTHONDONTWRITEBYTECODE': '1',
                    **{key: os.environ[key] for key in ('PYTHONHOME', 'PYTHONPATH', 'PYTHONNOUSERSITE', 'PLAYWRIGHT_BROWSERS_PATH') if key in os.environ}}}
        path = folder / (suffix + '.plist')
        with path.open('wb') as file:
            plistlib.dump(spec, file)
        loaded = subprocess.run(['launchctl', 'print', DOMAIN + '/' + label], capture_output=True).returncode == 0
        if not loaded and state(port) is None:
            subprocess.run(['launchctl', 'bootstrap', DOMAIN, str(path)], check=True)
        elif loaded and state(port) is None:
            subprocess.run(['launchctl', 'kickstart', DOMAIN + '/' + label], check=True)
        for _ in range(30):
            if state(port) is not None:
                break
            time.sleep(.5)
        else:
            raise RuntimeError('服务未就绪，请查看 ' + str(logs / (suffix + '.error.log')))
    print('直播采集台已在后台运行：http://127.0.0.1:8876\n无需保持终端或聊天窗口打开；不会自动跳转直播间。')


def status():
    for port in (8876, 8878):
        data = state(port)
        print(f'端口 {port}：' + ('运行中' if data else '未连接'))
        if port == 8876 and data:
            for a in data['accounts']:
                print(a['name'], a['status'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='启动或检查本机独立采集服务')
    parser.add_argument('action', choices=['start', 'status'], nargs='?', default='start')
    args = parser.parse_args()
    start() if args.action == 'start' else status()
