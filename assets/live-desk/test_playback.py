"""Playback path validation, frozen media snapshots and HTTP byte ranges."""
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from playback import Playback, byte_range
from providers import ffmpeg_path


class PlaybackTests(unittest.TestCase):
    def test_ranges(self):
        self.assertEqual(byte_range(None, 100), (0, 99))
        self.assertEqual(byte_range('bytes=10-20', 100), (10, 20))
        self.assertEqual(byte_range('bytes=10-', 100), (10, 99))
        self.assertEqual(byte_range('bytes=-10', 100), (90, 99))
        self.assertEqual(byte_range('bytes=0-999', 100), (0, 99))
        for value in ['bytes=100-', 'bytes=9-1', 'bytes=-0', 'bytes=-', 'bytes=0-1,3-4']:
            with self.assertRaises(ValueError):
                byte_range(value, 100)

    def test_snapshot_and_paths(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / 'recordings'
            folder.mkdir()
            source = folder / 'part-00000.ts'
            subprocess.run([ffmpeg_path(), '-hide_banner', '-loglevel', 'error', '-y', '-f', 'lavfi',
                            '-i', 'testsrc2=size=320x180:rate=25', '-t', '2', '-c:v', 'libx264',
                            '-preset', 'ultrafast', '-f', 'mpegts', str(source)], check=True)
            before = source.read_bytes()
            session = {'id': 'unit-test', 'folder': str(folder)}
            playback = Playback(root)
            for name in ['../part-00000.ts', '/tmp/part-00000.ts', 'capture.sqlite3', 'part-99999.ts']:
                with self.assertRaises(ValueError):
                    playback.prepare(session, name)
            job = playback.prepare(session, source.name)
            for _ in range(100):
                job = playback.public(job['id'])
                if job['status'] != 'preparing':
                    break
                time.sleep(.05)
            self.assertEqual(job['status'], 'ready', job)
            self.assertEqual(source.read_bytes(), before)
            result = subprocess.run([ffmpeg_path(), '-v', 'error', '-i', str(playback.jobs[job['id']]['path']),
                                     '-f', 'null', '-'], capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(playback.prepare(session, source.name)['id'], job['id'])


if __name__ == '__main__':
    unittest.main()
