"""时钟抽象：真实采集用系统单调时钟，模拟流程用可控虚拟时钟。"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone


class SystemClock:
    """真实时钟：单调时间用 time.monotonic_ns()，UTC 用系统 UTC 时间。"""

    def monotonic_ns(self) -> int:
        return time.monotonic_ns()

    def utc_iso(self) -> str:
        return datetime.now(timezone.utc).isoformat(timespec="microseconds")


class VirtualClock:
    """模拟用虚拟时钟：只有显式 advance() 才前进，便于快速验证完整流程。"""

    def __init__(
        self,
        start_monotonic_ns: int = 1_000_000_000,
        start_utc: datetime | None = None,
    ) -> None:
        self._start_mono = int(start_monotonic_ns)
        self._now = self._start_mono
        self._start_dt = start_utc or datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)

    def monotonic_ns(self) -> int:
        return self._now

    def utc_iso(self) -> str:
        delta_ns = self._now - self._start_mono
        dt = self._start_dt + timedelta(microseconds=delta_ns // 1000)
        return dt.isoformat(timespec="microseconds")

    def advance(self, seconds: float) -> int:
        if seconds < 0:
            raise ValueError("虚拟时钟不能后退")
        self._now += int(round(seconds * 1e9))
        return self._now

    def set_monotonic_ns(self, value: int) -> None:
        if value < self._now:
            raise ValueError("虚拟时钟不能后退")
        self._now = int(value)
