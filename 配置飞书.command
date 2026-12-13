#!/bin/zsh
set -eu
cd -- "${0:A:h}"
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
if ! command -v uv >/dev/null; then
  echo '未找到 uv，请参阅 FEISHU.md。'
  exit 1
fi
echo '仅配置独立飞书应用，不修改现有飞书 CLI 或其他机器人。首次使用会下载官方 SDK。'
exec uv run --no-project --python 3.12 --with-requirements bot_requirements.txt bot.py setup
