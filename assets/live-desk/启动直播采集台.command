#!/bin/zsh
set -e
cd "$(dirname "$0")"
if [[ ! -x .venv/bin/python ]]; then
  echo '首次使用需要安装运行环境。正在安装…'
  /bin/zsh ./安装依赖.command
fi
if (( $# > 0 )); then
  exec .venv/bin/python app.py --no-open "$@"
fi
exec .venv/bin/python service_control.py start
