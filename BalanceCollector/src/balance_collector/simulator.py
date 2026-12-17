"""测试与模拟用的数据帧编码工具（不能与真实采集数据混淆）。

这些函数只用于单元测试和后续阶段的模拟模式：把指定数值编码为
WT9011DCL-BT50 默认 0x55 0x61 运动帧，或 0x55 0x71 寄存器回读帧。
"""

from __future__ import annotations

import struct
from typing import Sequence

from .protocol import (
    RAW_SCALE_DIVISOR,
    ACCEL_SCALE_G,
    ANGLE_SCALE_DEG,
    FLAG_MOTION_DEFAULT,
    FLAG_REGISTER_RESPONSE,
    GYRO_SCALE_DEG_S,
    HEADER_BYTE,
)


def _clip_int16(value: int) -> int:
    return max(-32768, min(32767, int(value)))


def encode_motion_frame_raw(raw_values: Sequence[int]) -> bytes:
    """用 9 个原始 int16 值（Ax,Ay,Az,Wx,Wy,Wz,Roll,Pitch,Yaw）编码运动帧。"""
    if len(raw_values) != 9:
        raise ValueError("需要 9 个原始 int16 数值")
    values = [_clip_int16(round(v)) for v in raw_values]
    return bytes([HEADER_BYTE, FLAG_MOTION_DEFAULT]) + struct.pack("<9h", *values)


def encode_motion_frame(
    ax_g: float = 0.0,
    ay_g: float = 0.0,
    az_g: float = 1.0,
    wx_deg_s: float = 0.0,
    wy_deg_s: float = 0.0,
    wz_deg_s: float = 0.0,
    roll_deg: float = 0.0,
    pitch_deg: float = 0.0,
    yaw_deg: float = 0.0,
) -> bytes:
    """用物理量（g / deg/s / deg）编码运动帧，数值取整到最近 LSB。"""
    raw_values = [
        round(ax_g / ACCEL_SCALE_G * RAW_SCALE_DIVISOR),
        round(ay_g / ACCEL_SCALE_G * RAW_SCALE_DIVISOR),
        round(az_g / ACCEL_SCALE_G * RAW_SCALE_DIVISOR),
        round(wx_deg_s / GYRO_SCALE_DEG_S * RAW_SCALE_DIVISOR),
        round(wy_deg_s / GYRO_SCALE_DEG_S * RAW_SCALE_DIVISOR),
        round(wz_deg_s / GYRO_SCALE_DEG_S * RAW_SCALE_DIVISOR),
        round(roll_deg / ANGLE_SCALE_DEG * RAW_SCALE_DIVISOR),
        round(pitch_deg / ANGLE_SCALE_DEG * RAW_SCALE_DIVISOR),
        round(yaw_deg / ANGLE_SCALE_DEG * RAW_SCALE_DIVISOR),
    ]
    return encode_motion_frame_raw(raw_values)


def encode_register_frame(start_register: int, register_values: Sequence[int]) -> bytes:
    """编码 20 字节 0x55 0x71 寄存器回读帧（起始地址 2 字节 + 8 个寄存器）。"""
    values = list(register_values)
    if len(values) != 8:
        raise ValueError("寄存器回读帧固定包含 8 个寄存器值")
    payload = struct.pack("<H", start_register) + struct.pack("<8h", *values)
    frame = bytes([HEADER_BYTE, FLAG_REGISTER_RESPONSE]) + payload
    assert len(frame) == 20
    return frame
