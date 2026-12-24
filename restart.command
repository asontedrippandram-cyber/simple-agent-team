#!/bin/bash
set -eu
cd -P -- "$(dirname "$0")"
# 若存在运行中的任务，会在终端列出并要求输入 y 确认后才重启服务。
export PATH="$PATH:$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin"
exec python3 -B -m duet_core.launcher restart
