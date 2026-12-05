#!/usr/bin/env python3
"""Local Live Desk launcher and control client. Does not handle raw credentials."""
import argparse
import json
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_WORKSPACE = Path.home() / 'Library/Application Support/LiveDesk/skill-workspace'


def api(base, path, payload=None):
    parsed = urllib.parse.urlsplit(base)
    if parsed.scheme != 'http' or parsed.hostname not in ('127.0.0.1', 'localhost') or parsed.username:
        raise ValueError('只允许连接本机 Live Desk 后台')
    headers = {}
    body = None
    if payload is not None:
        with urllib.request.urlopen(base + '/', timeout=8) as response:
            match = re.search(r'name="csrf-token" content="([^"]+)"', response.read().decode())
        if not match:
            raise ValueError('未找到本机后台校验信息')
        headers = {'Content-Type': 'application/json', 'X-CSRF-Token': match[1]}
        body = json.dumps(payload).encode()
    request = urllib.request.Request(base + path, data=body, headers=headers)
    with urllib.request.urlopen(request, timeout=35) as response:
        data = response.read()
        return data if 'zip' in response.headers.get('Content-Type', '') else json.loads(data)


def prepare(workspace):
    marker = workspace / '.live-desk-skill.json'
    if workspace.exists() and any(workspace.iterdir()):
        if not marker.is_file() or not (workspace / 'app.py').is_file():
            raise ValueError('目标目录已有其他文件，未覆盖；请用 --workspace 指定空目录')
        return
    workspace.mkdir(parents=True, exist_ok=True)
    shutil.copytree(SKILL_ROOT / 'assets/live-desk', workspace, dirs_exist_ok=True)
    marker.write_text(json.dumps({'skill': 'live-desk', 'version': '1.4.0'}))


def main():
    parser = argparse.ArgumentParser(description='直播采集台 · #大冰的小屋#')
    parser.add_argument('--workspace', type=Path, default=DEFAULT_WORKSPACE)
    parser.add_argument('--base-url', default='http://127.0.0.1:8878')
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('prepare', 'install', 'start', 'status', 'accounts', 'sessions', 'pause-all'):
        commands.add_parser(name)
    add = commands.add_parser('add')
    add.add_argument('--platform', choices=['douyin', 'kuaishou', 'demo'], required=True)
    add.add_argument('--name', required=True)
    add.add_argument('--url', default='')
    add.add_argument('--start', action='store_true', help='明确要求添加后立即监控')
    for name in ('monitor', 'pause', 'check', 'authenticate'):
        command = commands.add_parser(name)
        command.add_argument('--account', required=True)
    export = commands.add_parser('export-ai')
    export.add_argument('--session', required=True)
    export.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.command in ('prepare', 'install', 'start'):
        if sys.platform != 'darwin':
            raise ValueError('当前安装和后台服务脚本适用于 macOS；其他系统请按文档手动运行')
        prepare(args.workspace)
        if args.command == 'install':
            subprocess.run(['/bin/zsh', str(args.workspace / '安装依赖.command')], cwd=args.workspace, check=True)
        elif args.command == 'start':
            python = args.workspace / '.venv/bin/python'
            if not python.is_file():
                raise ValueError('尚未安装运行依赖，请先执行 install')
            subprocess.run([str(python), str(args.workspace / 'service_control.py'), 'start'], cwd=args.workspace, check=True)
        print(json.dumps({'workspace': str(args.workspace), 'command': args.command}, ensure_ascii=False))
        return
    if args.command in ('status', 'accounts', 'sessions'):
        state = api(args.base_url, '/api/state')
        if args.command == 'status':
            result = {'ui_version': state.get('version'), 'engine_version': state.get('engine_version', state.get('version')),
                      'accounts': len(state['accounts']), 'monitoring': sum(bool(a['enabled']) for a in state['accounts']),
                      'recording': sum(not s['ended'] for s in state['sessions']), 'data_dir': state['data_dir']}
        else:
            result = state[args.command]
    elif args.command == 'pause-all':
        result = api(args.base_url, '/api/monitoring/pause-all', {})
    elif args.command == 'add':
        result = api(args.base_url, '/api/accounts', {'name': args.name, 'platform': args.platform, 'url': args.url,
                                                    'config': {'comments': True}})
        if args.start:
            api(args.base_url, '/api/accounts/' + urllib.parse.quote(result['id'], safe='') + '/start', {})
    elif args.command in ('monitor', 'pause', 'check', 'authenticate'):
        action = {'monitor': 'start'}.get(args.command, args.command)
        result = api(args.base_url, '/api/accounts/' + urllib.parse.quote(args.account, safe='') + '/' + action, {})
    else:
        if args.output.exists():
            raise ValueError('输出文件已存在，未覆盖；请换一个文件名')
        data = api(args.base_url, '/api/sessions/' + urllib.parse.quote(args.session, safe='') + '/ai-bundle')
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open('xb') as file:
            file.write(data)
        result = {'output': str(args.output), 'bytes': len(data)}
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    try:
        main()
    except urllib.error.HTTPError as error:
        try:
            message = json.loads(error.read()).get('error', str(error.code))
        except (ValueError, AttributeError):
            message = str(error.code)
        raise SystemExit('本机后台返回：' + message)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error))
