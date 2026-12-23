#!/usr/bin/env python3
"""双轨同行 · Tandem 命令行入口（alongside.top）。

极简零依赖双 Agent 协作编排器：实施者 × 独立验证者。
用法：
  python3 tandem.py serve --home
  python3 tandem.py run PLAN.md
  python3 tandem.py install-launcher

同时完整兼容 `duet.py` 入口与 `.duet/` 目录结构。
"""

from __future__ import annotations

from duet import *  # noqa: F401, F403
from duet_core.cli import main

if __name__ == "__main__":
    main()
