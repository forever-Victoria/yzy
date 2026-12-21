"""生成传感器配置指令。"""

from __future__ import annotations

UNLOCK_COMMAND = bytes.fromhex("FF AA 69 88 B5")
SAVE_COMMAND = bytes.fromhex("FF AA 00 00 00")

RATE_CODES: dict[int, int] = {
    10: 0x06,
    50: 0x08,
    100: 0x09,
}


def build_set_rate_command(rate_hz: int) -> bytes:
    if rate_hz not in RATE_CODES:
        raise ValueError(
            f"不支持的速率 {rate_hz} Hz；仅允许 {sorted(RATE_CODES)} Hz"
        )
    return bytes([0xFF, 0xAA, 0x03, RATE_CODES[rate_hz], 0x00])
