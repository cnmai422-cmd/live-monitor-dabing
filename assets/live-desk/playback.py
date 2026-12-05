"""On-demand, local MP4 snapshots of TS segments, independent of recording."""
import hashlib
import re
import shutil
import subprocess
import threading
from pathlib import Path

from providers import ffmpeg_path


class Playback:
    def __init__(self, root):
        self.root = Path(root) / 'previews'
        self.lock = threading.Lock()
        self.jobs = {}
        self.busy = False

    def prepare(self, session, name):
        if not re.fullmatch(r'part-\d+\.ts', name):
            raise ValueError('请选择有效的录像分段')
        folder = Path(session['folder']).resolve()
        source = (folder / name).resolve()
        if source.parent != folder or not source.is_file():
            raise ValueError('录像分段不存在')
        size = source.stat().st_size
        if size < 188:
            raise ValueError('录像正在写入首帧，请稍后重试')
        version = hashlib.sha256(f'{session["id"]}:{name}:{size}:{source.stat().st_mtime_ns}'.encode()).hexdigest()[:24]
        with self.lock:
            # A browser may repeat a request while the active segment grows.
            for key, job in self.jobs.items():
                if job['session'] == session['id'] and job['name'] == name and job['status'] == 'preparing':
                    return self.public(key)
            if version in self.jobs and self.jobs[version]['status'] != 'error':
                return self.public(version)
            if self.busy:
                raise ValueError('另一个视频预览正在准备，请稍后再试')
            if not ffmpeg_path():
                raise ValueError('未找到 FFmpeg，无法准备视频预览')
            if shutil.disk_usage(folder).free < size * 2 + 256 * 1024**2:
                raise ValueError('剩余空间不足，请先释放磁盘空间后重试预览')
            self.jobs[version] = {'session': session['id'], 'name': name, 'status': 'preparing'}
            self.busy = True
        threading.Thread(target=self.convert, args=(version, source, size), daemon=True).start()
        return self.public(version)

    def public(self, key):
        job = self.jobs.get(key)
        if not job:
            return None
        return {'id': key, 'status': job['status'], 'error': job.get('error'),
                'url': f'/api/sessions/{job["session"]}/preview/{key}' if job['status'] == 'ready' else None}

    def convert(self, key, source, size):
        job = self.jobs[key]
        target_dir = self.root / job['session']
        target_dir.mkdir(parents=True, exist_ok=True)
        snapshot = target_dir / f'{key}.ts'
        target = target_dir / f'{key}.mp4'
        try:
            # Freeze the byte boundary so an active recording cannot keep the
            # converter reading forever. Never change the original segment.
            with source.open('rb') as src, snapshot.open('wb') as dst:
                remaining = size
                while remaining:
                    block = src.read(min(1024 * 1024, remaining))
                    if not block:
                        break
                    dst.write(block)
                    remaining -= len(block)
            result = subprocess.run([ffmpeg_path(), '-hide_banner', '-loglevel', 'error', '-y',
                                     '-fflags', '+genpts', '-i', str(snapshot), '-map', '0:v:0?', '-map', '0:a:0?',
                                     '-c', 'copy', '-movflags', '+faststart', '-avoid_negative_ts', 'make_zero', str(target)],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=180)
            if result.returncode or not target.exists() or target.stat().st_size < 100:
                raise RuntimeError('录像首段尚未完整或格式不支持，请稍后重试或下载原文件')
            with self.lock:
                job['path'] = target
                job['status'] = 'ready'
                # Keep the newest two snapshots for this segment.
                older = [k for k, j in self.jobs.items() if k != key and j['session'] == job['session']
                         and j['name'] == job['name'] and j['status'] == 'ready']
                for old in older[:-1]:
                    self.jobs.pop(old)['path'].unlink(missing_ok=True)
        except Exception as exc:
            target.unlink(missing_ok=True)
            with self.lock:
                job['status'] = 'error'
                job['error'] = str(exc) if isinstance(exc, RuntimeError) else '视频预览准备失败，请重试或下载原文件'
        finally:
            snapshot.unlink(missing_ok=True)
            with self.lock:
                self.busy = False


def byte_range(header, size):
    """One RFC 9110 byte range, including open and suffix ranges."""
    if not header:
        return 0, size - 1
    match = re.fullmatch(r'bytes=(\d*)-(\d*)', header.strip())
    if not match or not any(match.groups()) or size <= 0:
        raise ValueError('无效的视频范围')
    left, right = match.groups()
    if not left:
        if int(right) == 0:
            raise ValueError('无效的视频范围')
        return max(0, size - int(right)), size - 1
    start, end = int(left), min(int(right), size - 1) if right else size - 1
    if start >= size or end < start:
        raise ValueError('无效的视频范围')
    return start, end
