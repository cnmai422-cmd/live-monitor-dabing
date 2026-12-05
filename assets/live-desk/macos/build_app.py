"""Build an offline Apple Silicon .app using the project's installed runtime."""
import os
import sys
import plistlib
import shutil
import subprocess
import zipfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
ROOT = BASE.parent
DIST = BASE / 'dist'
APP = DIST / '直播采集台.app'
CONTENTS = APP / 'Contents'
RESOURCES = CONTENTS / 'Resources'
BUILD = BASE / 'build-macos'
PYTHON = Path(os.environ.get('LIVE_DESK_BUILD_PYTHON', sys.base_prefix))
PACKAGES = BASE / '.venv/lib/python3.12/site-packages'


def run(*args, **kwargs):
    subprocess.run(args, check=True, **kwargs)


def main():
    DIST.mkdir(exist_ok=True)
    BUILD.mkdir(exist_ok=True)
    (CONTENTS / 'MacOS').mkdir(parents=True, exist_ok=True)
    RESOURCES.mkdir(parents=True, exist_ok=True)
    print('编译 Mac 原生窗口…', flush=True)
    env = dict(os.environ, CLANG_MODULE_CACHE_PATH=str(BUILD / 'module-cache'))
    run('swiftc', '-parse-as-library', '-swift-version', '5', '-O', '-target', 'arm64-apple-macosx12.0',
        '-module-cache-path', str(BUILD / 'module-cache'), str(BASE / 'macos/LiveDesk.swift'),
        '-framework', 'AppKit', '-framework', 'WebKit', '-o', str(CONTENTS / 'MacOS/LiveDesk'), env=env)
    print('生成应用图标…', flush=True)
    run('swift', '-module-cache-path', str(BUILD / 'module-cache'), str(BASE / 'macos/make_icon.swift'), str(BUILD / 'icon.png'), env=env)
    iconset = BUILD / 'AppIcon.iconset'
    iconset.mkdir(exist_ok=True)
    for size in (16, 32, 128, 256, 512):
        for scale in (1, 2):
            name = f'icon_{size}x{size}' + ('@2x' if scale == 2 else '') + '.png'
            run('sips', '-z', str(size * scale), str(size * scale), str(BUILD / 'icon.png'), '--out', str(iconset / name), stdout=subprocess.DEVNULL)
    run('iconutil', '-c', 'icns', str(iconset), '-o', str(RESOURCES / 'AppIcon.icns'))
    print('封装 Python、FFmpeg 与采集依赖…', flush=True)
    ignore = shutil.ignore_patterns('__pycache__', '*.pyc', '*.pyo', '.DS_Store')
    for source, destination in ((PYTHON, RESOURCES / 'runtime'), (PACKAGES, RESOURCES / 'packages')):
        if destination.exists():
            shutil.rmtree(destination)
        shutil.copytree(source, destination, symlinks=True, ignore=ignore)
    engine = RESOURCES / 'engine'
    engine.mkdir(exist_ok=True)
    for name in ('app.py', 'engine.py', 'store.py', 'providers.py', 'douyin_messages.py', 'kuaishou_messages.py', 'timeline.py', 'playback.py',
                 'dashboard.py', 'service_control.py', 'requirements.txt'):
        shutil.copy2(BASE / name, engine / name)
    if (engine / 'static').exists():
        shutil.rmtree(engine / 'static')
    shutil.copytree(BASE / 'static', engine / 'static')
    shutil.copy2(BASE / 'macos/desktop_bootstrap.py', RESOURCES / 'desktop_bootstrap.py')
    with (CONTENTS / 'Info.plist').open('wb') as file:
        plistlib.dump({'CFBundleName': '直播采集台', 'CFBundleDisplayName': '直播采集台',
            'CFBundleExecutable': 'LiveDesk', 'CFBundleIdentifier': 'local.livedesk.desktop',
            'CFBundlePackageType': 'APPL', 'CFBundleShortVersionString': '1.4.0', 'CFBundleVersion': '4',
            'CFBundleIconFile': 'AppIcon', 'LSMinimumSystemVersion': '13.5',
            'NSHighResolutionCapable': True, 'NSSupportsAutomaticTermination': False,
            'NSAppTransportSecurity': {'NSAllowsLocalNetworking': True,
                'NSAllowsArbitraryLoadsInWebContent': True},
            'LiveDeskWorkspacePath': os.environ.get('LIVE_DESK_WORKSPACE_PATH', '')}, file)
    (RESOURCES / '使用说明.txt').write_text('直播采集台 · Mac App\n\n双击打开独立控制台。当前电脑继续使用原项目的数据和后台，不打断录像。\n关闭 App 不停止录制；在工作台菜单中可以停止全部监控或打开数据目录。\n\n可将 App 拖入「应用程序」。本包适用于 Apple Silicon Mac，内含运行环境。\n如果原项目不存在，会在 ~/Library/Application Support/LiveDesk 创建新的本机工作空间。\n\n不自动跳转或打开直播间。\n', encoding='utf-8')
    print('签名并验证应用…', flush=True)
    # Ad-hoc signatures allow local use without an Apple developer account.
    run('codesign', '--force', '--deep', '--sign', '-', str(APP))
    run('codesign', '--verify', '--deep', '--strict', str(APP))
    archive = DIST / '直播采集台-Mac.zip'
    print('生成 UTF-8 压缩包…', flush=True)
    with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=6) as package:
        package.write(APP, APP.name)
        for path in sorted(APP.rglob('*')):
            name = path.relative_to(DIST).as_posix()
            if path.is_symlink():
                info = zipfile.ZipInfo(name)
                info.create_system = 3
                info.external_attr = path.lstat().st_mode << 16
                package.writestr(info, os.readlink(path))
            else:
                package.write(path, name)
    print(APP, flush=True)


if __name__ == '__main__':
    main()
