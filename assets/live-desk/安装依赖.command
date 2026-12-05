#!/bin/zsh
set -e
cd "$(dirname "$0")"
export UV_CACHE_DIR="$PWD/.cache/uv"
export UV_PYTHON_INSTALL_DIR="$PWD/.python"
export UV_PYTHON_BIN_DIR="$PWD/.bin"
if [[ -x ../.runtime/bootstrap/bin/uv ]]; then
  capture_uv='../.runtime/bootstrap/bin/uv'
elif command -v uv >/dev/null 2>&1; then
  capture_uv="$(command -v uv)"
else
  python3 -m pip install --target .bootstrap uv
  capture_uv="$PWD/.bootstrap/bin/uv"
fi
if [[ ! -x .venv/bin/python ]]; then
  "$capture_uv" python install 3.12
  "$capture_uv" venv .venv --python 3.12
fi
"$capture_uv" pip install --python .venv/bin/python -r requirements.txt
if [[ ! -d '/Applications/Google Chrome.app' ]]; then
  export PLAYWRIGHT_BROWSERS_PATH="$PWD/.browsers"
  .venv/bin/python -m playwright install chromium
fi
echo '安装完成。双击「启动直播采集台.command」即可使用。'
