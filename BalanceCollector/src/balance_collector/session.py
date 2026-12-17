"""采集会话：统一处理通知时间戳、解析、文件写入与质量统计。

支持：
  - 阶段 1 命令行工具的真实 BLE 会话；
  - 阶段 2 工作台的真实/模拟会话（通过 clock/mode/data_source 参数区分）；
  - 程序重启后的断点续接（resume_state，追加写入已有 IMU 文件并明确标记中断）。
"""

from __future__ import annotations

import csv
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import SCHEMA_VERSION, __version__
from .protocol import MotionSample, MotionStreamParser
from .storage import CaptureStore

DEFAULT_LONG_GAP_THRESHOLD_S = 1.0

TIME_BASE_NOTE = (
    "receive_monotonic_ns 来自采集程序所在电脑的 time.monotonic_ns() 同一单调时钟，"
    "仅在同一运行环境中可比较，跨程序重启不等价于绝对时间；receive_utc 为对应 UTC 时间，"
    "用于追踪真实日期。接收时间不是传感器真实采样时间；同一通知内的多帧拥有相同接收时间。"
)


def utc_now_iso() -> str:
    """返回带时区的 UTC ISO-8601 时间字符串（微秒精度）。"""
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _round_or_none(value: float | None, digits: int = 3) -> float | None:
    if value is None:
        return None
    return round(value, digits)


def load_resume_state(
    imu_dir: str | Path,
    *,
    long_gap_threshold_s: float = DEFAULT_LONG_GAP_THRESHOLD_S,
) -> dict[str, Any]:
    """从已有 IMU 目录的 CSV 与质量日志重建续接所需的会话状态。

    样本/通知计数与时间从 CSV 实际行重建（即使上次质量日志快照略旧），
    解析异常/指令/断连/备注从已有 quality_log.json 继承。
    """
    imu_path = Path(imu_dir)
    raw_path = imu_path / "imu_raw.csv"
    notif_path = imu_path / "imu_notifications.csv"
    quality_path = imu_path / "quality_log.json"
    quality: dict[str, Any] = {}
    if quality_path.exists():
        try:
            quality = json.loads(quality_path.read_text(encoding="utf-8"))
        except Exception:
            quality = {}

    with open(raw_path, "r", encoding="utf-8", newline="") as fh:
        raw_rows = list(csv.DictReader(fh))
    with open(notif_path, "r", encoding="utf-8", newline="") as fh:
        notif_rows = list(csv.DictReader(fh))

    start_mono = quality.get("start", {}).get("monotonic_ns")
    if start_mono is None and raw_rows:
        start_mono = int(raw_rows[0]["receive_monotonic_ns"])
    if start_mono is None and notif_rows:
        start_mono = int(notif_rows[0]["receive_monotonic_ns"])
    start_mono = int(start_mono or 0)

    def elapsed(ns: int) -> float:
        return round((ns - start_mono) / 1e9, 6)

    threshold_ns = int(long_gap_threshold_s * 1e9)
    first_notif_ns: int | None = None
    last_notif_ns: int | None = None
    max_notif_gap_ns = 0
    long_gaps: list[dict[str, Any]] = []
    prev_notif_id: int | None = None
    prev_notif_ns: int | None = None
    for row in notif_rows:
        nid = int(row["notification_id"])
        ns = int(row["receive_monotonic_ns"])
        if first_notif_ns is None:
            first_notif_ns = ns
        if prev_notif_ns is not None:
            gap = ns - prev_notif_ns
            if gap > max_notif_gap_ns:
                max_notif_gap_ns = gap
            if gap >= threshold_ns:
                long_gaps.append(
                    {
                        "previous_notification_id": prev_notif_id,
                        "notification_id": nid,
                        "gap_start_monotonic_ns": prev_notif_ns,
                        "gap_end_monotonic_ns": ns,
                        "gap_start_elapsed_s": elapsed(prev_notif_ns),
                        "gap_end_elapsed_s": elapsed(ns),
                        "duration_s": round(gap / 1e9, 6),
                    }
                )
        last_notif_ns = ns
        prev_notif_ns = ns
        prev_notif_id = nid

    first_sample_ns: int | None = None
    last_sample_ns: int | None = None
    max_sample_gap_ns = 0
    latest_sample: MotionSample | None = None
    latest_sample_ns: int | None = None
    latest_notif_of_sample: int | None = None
    prev_sample_ns: int | None = None
    for row in raw_rows:
        ns = int(row["receive_monotonic_ns"])
        if first_sample_ns is None:
            first_sample_ns = ns
        if prev_sample_ns is not None:
            gap = ns - prev_sample_ns
            if gap > max_sample_gap_ns:
                max_sample_gap_ns = gap
        prev_sample_ns = ns
        last_sample_ns = ns
        latest_sample_ns = ns
        latest_notif_of_sample = int(row["notification_id"])
        latest_sample = MotionSample(
            ax_g=float(row["ax_g"]),
            ay_g=float(row["ay_g"]),
            az_g=float(row["az_g"]),
            wx_deg_s=float(row["wx_deg_s"]),
            wy_deg_s=float(row["wy_deg_s"]),
            wz_deg_s=float(row["wz_deg_s"]),
            roll_deg=float(row["roll_deg"]),
            pitch_deg=float(row["pitch_deg"]),
            yaw_deg=float(row["yaw_deg"]),
        )

    anomalies = list(quality.get("parse_anomalies") or [])
    anomaly_seq = max((int(a.get("sequence", 0)) for a in anomalies), default=0)
    last_notif_id = int(notif_rows[-1]["notification_id"]) if notif_rows else 0

    return {
        "start_monotonic_ns": start_mono,
        "start_utc": quality.get("start", {}).get("utc"),
        "notification_count": len(notif_rows),
        "sample_count": len(raw_rows),
        "next_notification_id": last_notif_id + 1,
        "register_frame_count": int(quality.get("counts", {}).get("register_frames", 0)),
        "total_notification_bytes": sum(int(r["byte_length"]) for r in notif_rows),
        "first_notif_ns": first_notif_ns,
        "last_notif_ns": last_notif_ns,
        "first_sample_ns": first_sample_ns,
        "last_sample_ns": last_sample_ns,
        "max_notif_gap_ns": max_notif_gap_ns,
        "max_sample_gap_ns": max_sample_gap_ns,
        "long_gaps": long_gaps,
        "previous_notification_id": prev_notif_id,
        "latest_sample": latest_sample,
        "latest_sample_ns": latest_sample_ns,
        "latest_sample_notification_id": latest_notif_of_sample,
        "anomalies": anomalies,
        "anomaly_sequence": anomaly_seq,
        "disconnects": list(quality.get("disconnects") or []),
        "commands": list(quality.get("commands") or []),
        "notes": list(quality.get("notes") or []),
        "interruptions": list(quality.get("interruptions") or []),
        "prior_quality_status": quality.get("status"),
    }


class AcquisitionSession:
    """一次原始采集会话。

    on_notification 应在 BLE 通知回调中立即调用；本类只做内存解析与
    缓冲写入，实际 flush 由调用方以较低频率触发，避免阻塞 BLE 接收。
    """

    def __init__(
        self,
        store: CaptureStore,
        *,
        device_info: dict[str, Any] | None = None,
        configured_rate_hz: int | None = None,
        rate_configuration: str = "unchanged_device_default",
        prior_commands: list[dict[str, Any]] | None = None,
        notes: list[str] | None = None,
        long_gap_threshold_s: float = DEFAULT_LONG_GAP_THRESHOLD_S,
        start_monotonic_ns: int | None = None,
        start_utc: str | None = None,
        clock: Any | None = None,
        tool_name: str = "BalanceCollector imu_test",
        mode: str = "real_ble",
        data_source: str = "real_device",
        resume_state: dict[str, Any] | None = None,
    ) -> None:
        self.store = store
        self.parser = MotionStreamParser()
        self._clock = clock
        self.tool_name = tool_name
        self.mode = mode
        self.data_source = data_source
        self.device_info = dict(device_info or {})
        self.configured_rate_hz = configured_rate_hz
        self.rate_configuration = rate_configuration
        self.long_gap_threshold_s = float(long_gap_threshold_s)
        self._long_gap_threshold_ns = int(self.long_gap_threshold_s * 1e9)

        if resume_state is not None:
            self.start_monotonic_ns = (
                int(start_monotonic_ns)
                if start_monotonic_ns is not None
                else int(resume_state.get("start_monotonic_ns") or self._now_ns())
            )
            self.start_utc = (
                start_utc
                or resume_state.get("start_utc")
                or self._now_utc()
            )
        else:
            self.start_monotonic_ns = (
                self._now_ns() if start_monotonic_ns is None else int(start_monotonic_ns)
            )
            self.start_utc = start_utc or self._now_utc()
        self.end_monotonic_ns: int | None = None
        self.end_utc: str | None = None

        self._session_id = store.output_dir.name
        self._status = "active"
        self._ended = False
        self._stop_note: str | None = None
        self._last_quality: dict[str, Any] | None = None
        self._notes: list[str] = []
        self._interruptions: list[dict[str, Any]] = []

        self._notification_count = 0
        self._next_notification_id = 1
        self._sample_count = 0
        self._register_frame_count = 0
        self._total_notification_bytes = 0
        self._anomaly_sequence = 0

        self._first_notif_ns: int | None = None
        self._last_notif_ns: int | None = None
        self._first_sample_ns: int | None = None
        self._last_sample_ns: int | None = None
        self._max_notif_gap_ns = 0
        self._max_sample_gap_ns = 0
        self._previous_notification_id: int | None = None

        self._latest_sample: MotionSample | None = None
        self._latest_sample_ns: int | None = None
        self._latest_sample_notification_id: int | None = None

        self._long_gaps: list[dict[str, Any]] = []
        self._anomalies: list[dict[str, Any]] = []
        self._disconnects: list[dict[str, Any]] = []
        self._commands: list[dict[str, Any]] = []

        if resume_state is not None:
            self._restore_resume_state(resume_state)
        self._notes.extend(notes or [])
        if resume_state is None:
            for entry in prior_commands or []:
                self._append_prior_command(entry)

    # ------------------------------------------------------------------ 时钟
    def _now_ns(self) -> int:
        if self._clock is not None:
            return int(self._clock.monotonic_ns())
        return time.monotonic_ns()

    def _now_utc(self) -> str:
        if self._clock is not None:
            return str(self._clock.utc_iso())
        return utc_now_iso()

    def _restore_resume_state(self, state: dict[str, Any]) -> None:
        self._notification_count = int(state.get("notification_count", 0))
        self._sample_count = int(state.get("sample_count", 0))
        self._next_notification_id = int(state.get("next_notification_id", 1))
        self._register_frame_count = int(state.get("register_frame_count", 0))
        self._total_notification_bytes = int(state.get("total_notification_bytes", 0))
        self._first_notif_ns = state.get("first_notif_ns")
        self._last_notif_ns = state.get("last_notif_ns")
        self._first_sample_ns = state.get("first_sample_ns")
        self._last_sample_ns = state.get("last_sample_ns")
        self._max_notif_gap_ns = int(state.get("max_notif_gap_ns", 0))
        self._max_sample_gap_ns = int(state.get("max_sample_gap_ns", 0))
        self._long_gaps = list(state.get("long_gaps") or [])
        self._previous_notification_id = state.get("previous_notification_id")
        self._latest_sample = state.get("latest_sample")
        self._latest_sample_ns = state.get("latest_sample_ns")
        self._latest_sample_notification_id = state.get("latest_sample_notification_id")
        self._anomalies = [dict(a) for a in (state.get("anomalies") or [])]
        self._anomaly_sequence = int(
            state.get("anomaly_sequence", len(self._anomalies))
        )
        self._disconnects = [dict(d) for d in (state.get("disconnects") or [])]
        self._commands = [dict(c) for c in (state.get("commands") or [])]
        self._notes = list(state.get("notes") or [])
        self._interruptions = [dict(i) for i in (state.get("interruptions") or [])]

    # ------------------------------------------------------------------ 属性
    @property
    def ended(self) -> bool:
        return self._ended

    @property
    def status(self) -> str:
        return self._status

    @property
    def notification_count(self) -> int:
        return self._notification_count

    @property
    def sample_count(self) -> int:
        return self._sample_count

    @property
    def anomaly_count(self) -> int:
        return len(self._anomalies)

    @property
    def register_frame_count(self) -> int:
        return self._register_frame_count

    @property
    def latest_sample(self) -> MotionSample | None:
        return self._latest_sample

    @property
    def latest_sample_monotonic_ns(self) -> int | None:
        return self._latest_sample_ns

    # ------------------------------------------------------------------ 内部
    def _elapsed_s(self, monotonic_ns: int) -> float:
        return round((monotonic_ns - self.start_monotonic_ns) / 1e9, 6)

    def _append_prior_command(self, entry: dict[str, Any]) -> None:
        mono = int(entry.get("monotonic_ns", self.start_monotonic_ns))
        utc = str(entry.get("utc_time") or self.start_utc)
        self._commands.append(
            {
                "purpose": entry.get("purpose", ""),
                "hex": entry.get("hex", ""),
                "success": bool(entry.get("success", False)),
                "error": entry.get("error"),
                "monotonic_ns": mono,
                "utc_time": utc,
                "elapsed_s": self._elapsed_s(mono),
                "before_recording_start": mono < self.start_monotonic_ns,
            }
        )

    def _append_anomaly(
        self,
        anomaly_type: str,
        notification_id: int | None,
        stream_offset: int,
        detail: str,
        data_hex: str,
        monotonic_ns: int,
        utc_time: str,
    ) -> None:
        self._anomaly_sequence += 1
        self._anomalies.append(
            {
                "sequence": self._anomaly_sequence,
                "notification_id": notification_id,
                "anomaly_type": anomaly_type,
                "stream_offset": stream_offset,
                "receive_monotonic_ns": monotonic_ns,
                "utc_time": utc_time,
                "elapsed_s": self._elapsed_s(monotonic_ns),
                "detail": detail,
                "data_hex": data_hex,
            }
        )

    def _account_feed_result(
        self,
        result: Any,
        notification_id: int | None,
        monotonic_ns: int,
        utc_time: str,
    ) -> None:
        self._register_frame_count += len(result.register_frames)
        for anomaly in result.anomalies:
            self._append_anomaly(
                anomaly.anomaly_type,
                anomaly.notification_id,
                anomaly.stream_offset,
                anomaly.detail,
                anomaly.data_hex,
                monotonic_ns,
                utc_time,
            )
        for frame in result.frames:
            self._sample_count += 1
            sample_id = self._sample_count
            if notification_id is None:
                # 正常不会发生：运动帧总是在某次通知内完成
                raise RuntimeError("运动帧缺少通知编号")
            self.store.write_sample(
                sample_id=sample_id,
                notification_id=notification_id,
                frame_index_in_notification=frame.frame_index_in_notification,
                receive_monotonic_ns=monotonic_ns,
                receive_utc=utc_time,
                ax_g=frame.sample.ax_g,
                ay_g=frame.sample.ay_g,
                az_g=frame.sample.az_g,
                wx_deg_s=frame.sample.wx_deg_s,
                wy_deg_s=frame.sample.wy_deg_s,
                wz_deg_s=frame.sample.wz_deg_s,
                roll_deg=frame.sample.roll_deg,
                pitch_deg=frame.sample.pitch_deg,
                yaw_deg=frame.sample.yaw_deg,
            )
            if self._first_sample_ns is None:
                self._first_sample_ns = monotonic_ns
            elif self._last_sample_ns is not None:
                gap = monotonic_ns - self._last_sample_ns
                if gap > self._max_sample_gap_ns:
                    self._max_sample_gap_ns = gap
            self._last_sample_ns = monotonic_ns
            self._latest_sample = frame.sample
            self._latest_sample_ns = monotonic_ns
            self._latest_sample_notification_id = notification_id

    # ------------------------------------------------------------------ 写入
    def on_notification(
        self,
        data: bytes,
        *,
        notification_id: int | None = None,
        receive_monotonic_ns: int | None = None,
        receive_utc: str | None = None,
    ) -> None:
        """处理一次 BLE 原始通知（bytes 或 bytearray）。"""
        if self._ended:
            raise RuntimeError("采集会话已结束，不能继续写入通知")

        data_bytes = bytes(data)
        mono = self._now_ns() if receive_monotonic_ns is None else int(receive_monotonic_ns)
        utc = receive_utc or self._now_utc()

        if notification_id is None:
            notif_id = self._next_notification_id
        else:
            notif_id = int(notification_id)
        self._next_notification_id = max(self._next_notification_id, notif_id + 1)

        self._notification_count += 1
        self._total_notification_bytes += len(data_bytes)

        # 检查通知间隔（长间隔单独记录，不伪造时间补齐）
        if self._last_notif_ns is not None:
            gap_ns = mono - self._last_notif_ns
            if gap_ns > self._max_notif_gap_ns:
                self._max_notif_gap_ns = gap_ns
            if gap_ns >= self._long_gap_threshold_ns:
                self._long_gaps.append(
                    {
                        "previous_notification_id": self._previous_notification_id,
                        "notification_id": notif_id,
                        "gap_start_monotonic_ns": self._last_notif_ns,
                        "gap_end_monotonic_ns": mono,
                        "gap_start_elapsed_s": self._elapsed_s(self._last_notif_ns),
                        "gap_end_elapsed_s": self._elapsed_s(mono),
                        "duration_s": round(gap_ns / 1e9, 6),
                    }
                )
        else:
            self._first_notif_ns = mono
        self._last_notif_ns = mono
        self._previous_notification_id = notif_id

        self.store.write_notification(notif_id, mono, utc, data_bytes)

        feed_result = self.parser.feed(data_bytes, notif_id)
        self._account_feed_result(feed_result, notif_id, mono, utc)

    def record_disconnect(
        self,
        note: str = "",
        *,
        monotonic_ns: int | None = None,
        utc_time: str | None = None,
    ) -> None:
        if self._ended:
            return
        mono = self._now_ns() if monotonic_ns is None else int(monotonic_ns)
        utc = utc_time or self._now_utc()
        self._disconnects.append(
            {
                "monotonic_ns": mono,
                "utc_time": utc,
                "elapsed_s": self._elapsed_s(mono),
                "note": note or "BLE 连接断开",
            }
        )

    def record_interruption(
        self,
        note: str,
        *,
        monotonic_ns: int | None = None,
        utc_time: str | None = None,
    ) -> None:
        """记录采集中断（如程序重启续接），明确数据并非连续无缺。"""
        mono = self._now_ns() if monotonic_ns is None else int(monotonic_ns)
        utc = utc_time or self._now_utc()
        self._interruptions.append(
            {
                "monotonic_ns": mono,
                "utc_time": utc,
                "elapsed_s": self._elapsed_s(mono),
                "note": note,
            }
        )

    def record_command(
        self,
        purpose: str,
        command: bytes,
        success: bool,
        error: str | None = None,
        *,
        monotonic_ns: int | None = None,
        utc_time: str | None = None,
    ) -> None:
        mono = self._now_ns() if monotonic_ns is None else int(monotonic_ns)
        utc = utc_time or self._now_utc()
        self._commands.append(
            {
                "purpose": purpose,
                "hex": " ".join(f"{b:02X}" for b in command),
                "success": bool(success),
                "error": error,
                "monotonic_ns": mono,
                "utc_time": utc,
                "elapsed_s": self._elapsed_s(mono),
                "before_recording_start": mono < self.start_monotonic_ns,
            }
        )

    def add_note(self, note: str) -> None:
        self._notes.append(note)

    # ------------------------------------------------------------------ 统计
    def current_sample_rate_hz(self) -> float | None:
        if (
            self._sample_count < 2
            or self._first_sample_ns is None
            or self._last_sample_ns is None
            or self._last_sample_ns <= self._first_sample_ns
        ):
            return None
        return round(
            (self._sample_count - 1) / ((self._last_sample_ns - self._first_sample_ns) / 1e9),
            3,
        )

    def _measured(self, end_monotonic_ns: int | None) -> dict[str, Any]:
        measured: dict[str, Any] = {}

        sample_rate, sample_interval = self._rate_and_interval(
            self._sample_count, self._first_sample_ns, self._last_sample_ns
        )
        notif_rate, notif_interval = self._rate_and_interval(
            self._notification_count, self._first_notif_ns, self._last_notif_ns
        )
        measured["average_valid_sample_rate_hz"] = sample_rate
        measured["average_valid_sample_interval_ms"] = sample_interval
        measured["average_notification_rate_hz"] = notif_rate
        measured["average_notification_interval_ms"] = notif_interval
        measured["valid_samples_per_notification"] = (
            round(self._sample_count / self._notification_count, 3)
            if self._notification_count
            else None
        )
        measured["max_notification_gap_s"] = (
            round(self._max_notif_gap_ns / 1e9, 6) if self._notification_count >= 2 else None
        )
        measured["max_valid_sample_gap_s"] = (
            round(self._max_sample_gap_ns / 1e9, 6) if self._sample_count >= 2 else None
        )
        measured["first_valid_sample_elapsed_s"] = (
            self._elapsed_s(self._first_sample_ns) if self._first_sample_ns is not None else None
        )
        measured["last_valid_sample_elapsed_s"] = (
            self._elapsed_s(self._last_sample_ns) if self._last_sample_ns is not None else None
        )
        measured["first_notification_elapsed_s"] = (
            self._elapsed_s(self._first_notif_ns) if self._first_notif_ns is not None else None
        )
        measured["last_notification_elapsed_s"] = (
            self._elapsed_s(self._last_notif_ns) if self._last_notif_ns is not None else None
        )
        measured["long_notification_gaps_threshold_s"] = self.long_gap_threshold_s
        measured["long_notification_gaps"] = list(self._long_gaps)
        if end_monotonic_ns is not None:
            measured["total_duration_s"] = self._elapsed_s(end_monotonic_ns)
        return measured

    @staticmethod
    def _rate_and_interval(
        count: int, first_ns: int | None, last_ns: int | None
    ) -> tuple[float | None, float | None]:
        if count < 2 or first_ns is None or last_ns is None or last_ns <= first_ns:
            return None, None
        span_s = (last_ns - first_ns) / 1e9
        return round((count - 1) / span_s, 3), round((last_ns - first_ns) / (count - 1) / 1e6, 3)

    def _rate_configuration_info(self) -> dict[str, Any]:
        if self.mode == "simulated" or self.rate_configuration == "simulated":
            note = "模拟模式：数据由程序内部合成，不代表真实传感器配置、采样率或实验数据。"
        elif self.rate_configuration == "command_sent":
            note = "本工具已发送解锁、设置回传速率、保存配置指令；实际速率仍以 measured 中实测接收速率为准。"
        else:
            note = (
                "本工具未向设备发送速率设置指令，传感器保持原有配置；"
                "按协议默认应为 10Hz，但未读取寄存器确认，以实测接收速率为准。"
            )
        return {
            "configured_rate_hz": self.configured_rate_hz,
            "source": self.rate_configuration,
            "note": note,
        }

    def build_quality_log(
        self,
        *,
        status: str | None = None,
        end_monotonic_ns: int | None = None,
        end_utc: str | None = None,
        stop_note: str | None = None,
    ) -> dict[str, Any]:
        effective_status = status or self._status
        end_obj = None
        duration_s: float | None = None
        if end_monotonic_ns is not None and end_utc is not None:
            duration_s = self._elapsed_s(end_monotonic_ns)
            end_obj = {
                "monotonic_ns": end_monotonic_ns,
                "utc": end_utc,
                "elapsed_s": duration_s,
            }
        payload: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "tool": self.tool_name,
            "software_version": __version__,
            "session_id": self._session_id,
            "mode": self.mode,
            "data_source": self.data_source,
            "status": effective_status,
            "is_final": self._ended,
            "stop_note": stop_note,
            "device": self.device_info,
            "rate_configuration": self._rate_configuration_info(),
            "start": {
                "monotonic_ns": self.start_monotonic_ns,
                "utc": self.start_utc,
                "elapsed_s": 0.0,
            },
            "end": end_obj,
            "duration_s": duration_s,
            "counts": {
                "notifications": self._notification_count,
                "valid_samples": self._sample_count,
                "register_frames": self._register_frame_count,
                "parse_anomalies": len(self._anomalies),
                "notification_bytes": self._total_notification_bytes,
                "sample_rows_written": self.store.sample_rows_written,
                "notification_rows_written": self.store.notification_rows_written,
            },
            "measured": self._measured(end_monotonic_ns),
            "parse_anomalies": list(self._anomalies),
            "disconnects": list(self._disconnects),
            "interruptions": list(self._interruptions),
            "commands": list(self._commands),
            "notes": list(self._notes),
            "time_base_note": TIME_BASE_NOTE,
            "rate_note": (
                "有效接收速率按相邻有效样本的接收时间差估算，是电脑端接收时间统计，"
                "不是传感器真实采样时刻；协议没有样本序号，无法据此计算精确传输丢包率。"
            ),
        }
        return payload

    def snapshot(self, *, connected: bool = True) -> dict[str, Any]:
        """供命令行实时显示使用的当前状态快照。"""
        now_ns = self._now_ns()
        return {
            "elapsed_s": round((now_ns - self.start_monotonic_ns) / 1e9, 3),
            "connected": connected,
            "notification_count": self._notification_count,
            "sample_count": self._sample_count,
            "anomaly_count": len(self._anomalies),
            "register_frame_count": self._register_frame_count,
            "disconnect_count": len(self._disconnects),
            "latest_sample": self._latest_sample,
            "latest_sample_monotonic_ns": self._latest_sample_ns,
            "current_sample_rate_hz": self.current_sample_rate_hz(),
            "status": self._status,
            "ended": self._ended,
        }

    # ------------------------------------------------------------------ 收尾
    def flush(self) -> None:
        """把当前缓冲写入磁盘并刷新质量日志快照。"""
        if self._ended:
            return
        self.store.flush()
        self.store.write_quality_log(
            self.build_quality_log(status=self._status)
        )

    def finish(
        self,
        status: str,
        *,
        note: str | None = None,
        end_monotonic_ns: int | None = None,
        end_utc: str | None = None,
    ) -> dict[str, Any]:
        """结束采集：汇总解析残留、写最终 quality_log.json 并关闭文件。"""
        if self._ended:
            assert self._last_quality is not None
            return self._last_quality

        mono = self._now_ns() if end_monotonic_ns is None else int(end_monotonic_ns)
        utc = end_utc or self._now_utc()

        tail = self.parser.finish()
        self._account_feed_result(tail, None, mono, utc)

        self.end_monotonic_ns = mono
        self.end_utc = utc
        self._status = status
        self._stop_note = note
        self._ended = True

        payload = self.build_quality_log(
            status=status,
            end_monotonic_ns=mono,
            end_utc=utc,
            stop_note=note,
        )
        try:
            self.store.flush()
            self.store.write_quality_log(payload)
        finally:
            self.store.close()
        self._last_quality = payload
        return payload
