"""Start the existing workspace, or use the app's embedded offline runtime."""
import os
import subprocess
import sys
from pathlib import Path

resources = Path(__file__).resolve().parent
workspace = Path(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1] else None
env = dict(os.environ)
if workspace and (workspace / '.venv/bin/python').is_file() and (workspace / 'service_control.py').is_file():
    python = workspace / '.venv/bin/python'
    script = workspace / 'service_control.py'
    for key in ('PYTHONHOME', 'PYTHONPATH', 'LIVE_DESK_DATA_DIR', 'LIVE_DESK_PYTHON'):
        env.pop(key, None)
else:
    workspace = resources / 'engine'
    python = resources / 'runtime/bin/python3.12'
    script = workspace / 'service_control.py'
    data = Path.home() / 'Library/Application Support/LiveDesk'
    data.mkdir(parents=True, exist_ok=True)
    data.chmod(0o700)
    env.update({'PYTHONHOME': str(resources / 'runtime'),
                'PYTHONPATH': str(resources / 'packages'),
                'PYTHONNOUSERSITE': '1',
                'PYTHONDONTWRITEBYTECODE': '1',
                'LIVE_DESK_DATA_DIR': str(data),
                'LIVE_DESK_PYTHON': str(python)})
result = subprocess.run([str(python), str(script), 'start'], env=env, cwd=workspace)
sys.exit(result.returncode)
