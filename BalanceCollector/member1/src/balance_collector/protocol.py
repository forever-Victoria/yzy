"""解析传感器数据帧。"""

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
    """数据帧格式错误。"""


@dataclass(frozen=True)
class MotionSample:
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
    sample: MotionSample
    raw_frame: bytes
    frame_index_in_notification: int


@dataclass(frozen=True)
class ParseAnomaly:
    anomaly_type: str
    notification_id: int | None
    stream_offset: int
    detail: str
    data_hex: str


@dataclass
class FeedResult:
    frames: list[ParsedFrame] = field(default_factory=list)
    register_frames: list[bytes] = field(default_factory=list)
    anomalies: list[ParseAnomaly] = field(default_factory=list)


def format_hex(data: bytes, max_bytes: int | None = None) -> str:
    if max_bytes is not None and len(data) > max_bytes:
        shown = data[:max_bytes]
        return " ".join(f"{b:02X}" for b in shown) + f" ... (截断，共 {len(data)} 字节)"
    return " ".join(f"{b:02X}" for b in data)


def decode_int16_le(low_byte: int, high_byte: int) -> int:
    raw = (high_byte << 8) | low_byte
    if raw >= 0x8000:
        raw -= 0x10000
    return raw


def parse_motion_frame(frame: bytes) -> MotionSample:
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
    """从连续字节流中提取完整数据帧。"""

    def __init__(self) -> None:
        self._buffer = bytearray()
        self._stream_offset = 0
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
        frame_index = 0

        while True:
            if len(self._buffer) < 2:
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

            flag = self._buffer[1]
            if flag not in _SUPPORTED_FLAGS:
                offset = self._stream_offset
                bad = bytes(self._buffer[:2])
                del self._buffer[:1]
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
