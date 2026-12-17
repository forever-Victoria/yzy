#!/usr/bin/env python
"""BalanceCollector 阶段 3 桌面工作台入口：python workbench_gui.py 或双击 启动工作台.bat。"""

from __future__ import annotations

import sys
from pathlib import Path

_SRC_DIR = Path(__file__).resolve().parent / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from balance_collector.gui import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
