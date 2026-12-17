"""WT9011DCL-BT50 上位机→模块配置指令。

依据《蓝牙5.0协议.docx》：
  - 解锁（10 秒内有效）：FF AA 69 88 B5
  - 设置回传速率：FF AA 03 RATE 00
      0x06=10Hz（默认）、0x08=50Hz、0x09=100Hz
  - 保存配置：FF AA 00 00 00

注意：只有在真实硬件与正确的可写 characteristic 已确认后才发送这些指令；
阶段 1 默认不修改任何配置，仅当用户显式指定 --set-rate 时才发送。
"""

from __future__ import annotations

UNLOCK_COMMAND = bytes.fromhex("FF AA 69 88 B5")
SAVE_COMMAND = bytes.fromhex("FF AA 00 00 00")

RATE_CODES: dict[int, int] = {
    10: 0x06,
    50: 0x08,
    100: 0x09,
}


def build_set_rate_command(rate_hz: int) -> bytes:
    """构造设置回传速率指令。仅接受阶段 1 计划测试的 10/50/100 Hz。"""
    if rate_hz not in RATE_CODES:
        raise ValueError(
            f"不支持的速率 {rate_hz} Hz；阶段 1 仅允许 {sorted(RATE_CODES)} Hz"
        )
    return bytes([0xFF, 0xAA, 0x03, RATE_CODES[rate_hz], 0x00])
