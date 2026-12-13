#!/bin/zsh
set -eu
cd -- "${0:A:h}"
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
if [[ -f "$HOME/.config/gutan/feishu.json" || "${GUTAN_FEISHU_ENABLED:-0}" == "1" ]]; then
  if command -v uv >/dev/null; then
    exec uv run --no-project --python 3.12 --with-requirements bot_requirements.txt app.py --open
  fi
fi
if python3 -c 'import sys; assert sys.version_info >= (3,10)' 2>/dev/null; then
  exec python3 app.py --open
elif command -v uv >/dev/null; then
  exec uv run --no-project --python 3.12 app.py --open
else
  echo "请先安装 Python 3.10 以上版本或 uv"
  exit 1
fi
