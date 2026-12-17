"""WT9011DCL-BT50 默认 BLE 通知数据帧解析（0x55 0x61，20 字节）。

依据用户提供的《蓝牙5.0协议.docx》：
  - 默认输出帧：包头 0x55 + 标志 0x61 + 18 字节（9 个小端有符号 int16）。
  - 字段顺序：Ax, Ay, Az, Wx, Wy, Wz, Roll, Pitch, Yaw。
  - 加速度（g）：raw / 32768 * 16
  - 角速度（deg/s）：raw / 32768 * 2000
  - 角度（deg）：raw / 32768 * 180
  - 资料中 WY、WZ 公式疑似复制了 WX 的字节；本解析按字段表各轴使用各自的
    低/高字节（低字节在前）。
  - 另有 0x55 0x71 寄存器回读帧（同样 20 字节），不是默认运动样本，
    本解析器只识别并单独计数，不将其写入运动样本。
  - 默认帧没有文档定义的校验和或序号；协议也未定义样本序号。

关于分帧：BLE 通知可能包含多个完整帧，也可能在帧中间被拆开。解析器在
流缓冲区中寻找 0x55 0x61 包头，一旦确认包头即固定取后续 20 字节作为
一帧，因此不会把已确认帧载荷中偶然出现的 0x55 0x61 误判为新帧。
载荷中偶然出现包头模式且发生失步时，协议本身没有校验和可用于区分，
解析器会把无法识别的字节记录为解析异常，不丢弃、不填补、不生成假样本。
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

HEADER_BYTE = 0x55
FLAG_MOTION_DEFAULT = 0x61
FLAG_REGISTER_RESPONSE = 0x71
FRAME_LENGTH = 20

ACCEL_SCALE_G = 16.0
GYRO_SCALE_DEG_S = 2000.0
ANGLE_SCALE_DEG = 180.0
RAW_SCALE_DIVISOR = 32768.0

_SUPPORTED_FLAGS = (FLAG_MOTION_DEFAULT, FLAG_REGISTER_RESPONSE)


class ProtocolError(ValueError):
    """数据帧格式不符合协议定义。"""


@dataclass(frozen=True)
class MotionSample:
    """按协议换算后的九轴数值（加速度 g，角速度 deg/s，角度 deg）。"""

    ax_g: float
    ay_g: float
    az_g: float
    wx_deg_s: float
    wy_deg_s: float
    wz_deg_s: float
    roll_deg: float
    pitch_deg: float
    yaw_deg: float

    def acceleration_norm_g(self) -> float:
        return (self.ax_g ** 2 + self.ay_g ** 2 + self.az_g ** 2) ** 0.5


@dataclass(frozen=True)
class ParsedFrame:
    """一个成功解析的 0x55 0x61 运动帧。"""

    sample: MotionSample
    raw_frame: bytes
    frame_index_in_notification: int


@dataclass(frozen=True)
class ParseAnomaly:
    """解析异常记录（不丢弃信息，也不生成假数据填补）。"""

    anomaly_type: str
    notification_id: int | None
    stream_offset: int
    detail: str
    data_hex: str


@dataclass
class FeedResult:
    """一次 feed() 或 finish() 调用的结果。"""

    frames: list[ParsedFrame] = field(default_factory=list)
    register_frames: list[bytes] = field(default_factory=list)
    anomalies: list[ParseAnomaly] = field(default_factory=list)


def format_hex(data: bytes, max_bytes: int | None = None) -> str:
    """把字节格式化为大写、空格分隔的 HEX 字符串。"""
    if max_bytes is not None and len(data) > max_bytes:
        shown = data[:max_bytes]
        return " ".join(f"{b:02X}" for b in shown) + f" ... (截断，共 {len(data)} 字节)"
    return " ".join(f"{b:02X}" for b in data)


def decode_int16_le(low_byte: int, high_byte: int) -> int:
    """按小端组合低/高字节并解释为有符号 int16。"""
    raw = (high_byte << 8) | low_byte
    if raw >= 0x8000:
        raw -= 0x10000
    return raw


def parse_motion_frame(frame: bytes) -> MotionSample:
    """解析单个完整的 20 字节默认运动帧。"""
    if len(frame) != FRAME_LENGTH:
        raise ProtocolError(f"运动帧长度应为 {FRAME_LENGTH} 字节，实际 {len(frame)} 字节")
    if frame[0] != HEADER_BYTE or frame[1] != FLAG_MOTION_DEFAULT:
        raise ProtocolError(
            f"运动帧包头应为 55 61，实际 {frame[0]:02X} {frame[1]:02X}"
        )
    raws = struct.unpack("<9h", frame[2:20])
    ax, ay, az, wx, wy, wz, roll, pitch, yaw = raws
    return MotionSample(
        ax_g=ax / RAW_SCALE_DIVISOR * ACCEL_SCALE_G,
        ay_g=ay / RAW_SCALE_DIVISOR * ACCEL_SCALE_G,
        az_g=az / RAW_SCALE_DIVISOR * ACCEL_SCALE_G,
        wx_deg_s=wx / RAW_SCALE_DIVISOR * GYRO_SCALE_DEG_S,
        wy_deg_s=wy / RAW_SCALE_DIVISOR * GYRO_SCALE_DEG_S,
        wz_deg_s=wz / RAW_SCALE_DIVISOR * GYRO_SCALE_DEG_S,
        roll_deg=roll / RAW_SCALE_DIVISOR * ANGLE_SCALE_DEG,
        pitch_deg=pitch / RAW_SCALE_DIVISOR * ANGLE_SCALE_DEG,
        yaw_deg=yaw / RAW_SCALE_DIVISOR * ANGLE_SCALE_DEG,
    )


class MotionStreamParser:
    """面向连续 BLE 通知字节流的增量解析器。"""

    def __init__(self) -> None:
        self._buffer = bytearray()
        self._stream_offset = 0  # 缓冲区首字节在整个字节流中的绝对偏移
        self._total_finished = False

    @property
    def buffered_bytes(self) -> int:
        return len(self._buffer)

    @property
    def stream_offset(self) -> int:
        return self._stream_offset

    @staticmethod
    def _anomaly(
        anomaly_type: str,
        notification_id: int | None,
        offset: int,
        detail: str,
        data: bytes,
    ) -> ParseAnomaly:
        return ParseAnomaly(
            anomaly_type=anomaly_type,
            notification_id=notification_id,
            stream_offset=offset,
            detail=detail,
            data_hex=format_hex(data, max_bytes=256),
        )

    def feed(self, data: bytes, notification_id: int) -> FeedResult:
        """输入一次 BLE 通知的字节，返回本次新完成的帧、寄存器帧与异常。"""
        if self._total_finished:
            raise RuntimeError("解析器已调用 finish()，不能继续 feed")

        result = FeedResult()
        if not data:
            result.anomalies.append(
                self._anomaly(
                    "empty_notification",
                    notification_id,
                    self._stream_offset,
                    "收到空的 BLE 通知",
                    b"",
                )
            )
            return result

        self._buffer.extend(data)
        frame_index = 0  # 本通知内完成的运动帧序号（0 开始）

        while True:
            if len(self._buffer) < 2:
                # 只有 1 字节（可能是 0x55）或空，等待下一次通知补齐
                break

            if self._buffer[0] != HEADER_BYTE:
                next_pos = self._buffer.find(HEADER_BYTE)
                if next_pos == -1:
                    skipped = bytes(self._buffer)
                    offset = self._stream_offset
                    self._buffer.clear()
                    self._stream_offset += len(skipped)
                    result.anomalies.append(
                        self._anomaly(
                            "unexpected_bytes",
                            notification_id,
                            offset,
                            f"包头之外出现无法识别的字节，共跳过 {len(skipped)} 字节",
                            skipped,
                        )
                    )
                    break
                skipped = bytes(self._buffer[:next_pos])
                offset = self._stream_offset
                del self._buffer[:next_pos]
                self._stream_offset += next_pos
                result.anomalies.append(
                    self._anomaly(
                        "unexpected_bytes",
                        notification_id,
                        offset,
                        f"包头之前出现无法识别的字节，共跳过 {len(skipped)} 字节",
                        skipped,
                    )
                )
                continue

            # buffer[0] == 0x55
            flag = self._buffer[1]
            if flag not in _SUPPORTED_FLAGS:
                offset = self._stream_offset
                bad = bytes(self._buffer[:2])
                del self._buffer[:1]  # 只跳过这个 0x55，继续寻找下一个包头
                self._stream_offset += 1
                result.anomalies.append(
                    self._anomaly(
                        "unknown_flag",
                        notification_id,
                        offset,
                        f"0x55 后的标志位 0x{flag:02X} 不是 0x61/0x71，跳过 0x55",
                        bad,
                    )
                )
                continue

            if len(self._buffer) < FRAME_LENGTH:
                # 帧尚未收齐，等待后续通知（可能跨通知拆包）
                break

            frame = bytes(self._buffer[:FRAME_LENGTH])
            offset = self._stream_offset
            del self._buffer[:FRAME_LENGTH]
            self._stream_offset += FRAME_LENGTH

            if flag == FLAG_MOTION_DEFAULT:
                sample = parse_motion_frame(frame)
                result.frames.append(
                    ParsedFrame(
                        sample=sample,
                        raw_frame=frame,
                        frame_index_in_notification=frame_index,
                    )
                )
                frame_index += 1
            else:
                # 0x55 0x71：寄存器回读响应，不是默认运动样本
                if len(frame) != FRAME_LENGTH:
                    result.anomalies.append(
                        self._anomaly(
                            "invalid_register_frame",
                            notification_id,
                            offset,
                            "寄存器回读帧长度异常",
                            frame,
                        )
                    )
                else:
                    result.register_frames.append(frame)
        return result

    def finish(self) -> FeedResult:
        """结束字节流，报告残留的不完整数据（不生成假样本）。"""
        if self._total_finished:
            return FeedResult()
        self._total_finished = True
        result = FeedResult()
        if self._buffer:
            leftover = bytes(self._buffer)
            offset = self._stream_offset
            if len(leftover) >= 2 and leftover[0] == HEADER_BYTE and leftover[1] in _SUPPORTED_FLAGS:
                anomaly_type = "incomplete_frame"
                detail = (
                    f"采集结束时有一帧未收齐：期望 {FRAME_LENGTH} 字节，"
                    f"仅收到 {len(leftover)} 字节，已丢弃且不生成样本"
                )
            elif leftover[0] == HEADER_BYTE and len(leftover) == 1:
                anomaly_type = "incomplete_header"
                detail = "采集结束时残留单个 0x55 字节，无法构成帧，已丢弃"
            else:
                anomaly_type = "unexpected_bytes"
                detail = f"采集结束时有 {len(leftover)} 字节残留数据无法构成帧，已丢弃"
            result.anomalies.append(
                self._anomaly(anomaly_type, None, offset, detail, leftover)
            )
            self._buffer.clear()
            self._stream_offset += len(leftover)
        return result
