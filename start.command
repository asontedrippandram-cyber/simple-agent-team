#!/bin/bash
set -eu
cd -P -- "$(dirname "$0")"
# 服务已在运行时直接打开页面，不中断运行中的任务；如需重启请使用 restart.command。
export PATH="$PATH:$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin"
exec python3 -B -m duet_core.launcher ensure
