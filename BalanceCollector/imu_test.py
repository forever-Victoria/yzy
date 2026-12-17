#!/usr/bin/env python
"""BalanceCollector 阶段 1 入口：python imu_test.py <scan|inspect|record> ..."""

from __future__ import annotations

import sys
from pathlib import Path

_SRC_DIR = Path(__file__).resolve().parent / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from balance_collector.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
