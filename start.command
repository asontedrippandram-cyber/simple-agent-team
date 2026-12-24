#!/bin/bash
set -eu
cd -P -- "$(dirname "$0")"
# Finder 启动时也能找到用户安装的 CLI。启动器在同一把锁内完成停止、等待端口释放和启动。
export PATH="$PATH:$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin"
exec python3 -B -m duet_core.launcher start
