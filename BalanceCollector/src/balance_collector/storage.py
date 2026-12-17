"""阶段 1 采集文件写入：imu_raw.csv、imu_notifications.csv、quality_log.json。"""

from __future__ import annotations

import csv
import json
import os
from pathlib import Path
from typing import Any

RAW_COLUMNS = [
    "sample_id",
    "notification_id",
    "receive_monotonic_ns",
    "receive_utc",
    "ax_g",
    "ay_g",
    "az_g",
    "wx_deg_s",
    "wy_deg_s",
    "wz_deg_s",
    "roll_deg",
    "pitch_deg",
    "yaw_deg",
    "frame_index_in_notification",
]

NOTIFICATION_COLUMNS = [
    "notification_id",
    "receive_monotonic_ns",
    "receive_utc",
    "byte_length",
    "hex_data",
]


def _join_hex_spaced(data: bytes) -> str:
    return " ".join(f"{b:02X}" for b in data)


def _fmt_float(value: float) -> str:
    return f"{value:.6f}"


class CaptureStore:
    """唯一输出目录内的增量文件写入器。

    文件以独占方式创建，已存在的文件不会被覆盖；调用方应传入一个尚不
    存在的目录。所有 CSV 打开后立即写入表头并 flush，便于程序异常后
    尽可能保留已写入的数据。
    """

    def __init__(
        self,
        output_dir: str | os.PathLike[str],
        *,
        allow_existing_empty_dir: bool = False,
    ) -> None:
        self.output_dir = Path(output_dir)
        if allow_existing_empty_dir and self.output_dir.is_dir():
            # 工作台在创建组时已先建立 imu/ 子目录；这里只允许向其中新建文件，
            # 若文件已存在则 "x" 模式会报错，绝不覆盖已有数据。
            pass
        else:
            self.output_dir.mkdir(parents=True, exist_ok=False)
        self.raw_path = self.output_dir / "imu_raw.csv"
        self.notifications_path = self.output_dir / "imu_notifications.csv"
        self.quality_path = self.output_dir / "quality_log.json"

        self._raw_file = open(self.raw_path, "x", encoding="utf-8", newline="")
        self._notif_file = open(self.notifications_path, "x", encoding="utf-8", newline="")
        self._raw_writer = csv.writer(self._raw_file)
        self._notif_writer = csv.writer(self._notif_file)
        self._raw_writer.writerow(RAW_COLUMNS)
        self._notif_writer.writerow(NOTIFICATION_COLUMNS)
        self._raw_file.flush()
        self._notif_file.flush()
        self._closed = False
        self.notification_rows_written = 0
        self.sample_rows_written = 0

    @classmethod
    def open_existing(cls, output_dir: str | os.PathLike[str]) -> "CaptureStore":
        """为程序重启后的断点续接打开已有 IMU 文件（追加模式，不重写表头）。"""
        store = cls.__new__(cls)
        store.output_dir = Path(output_dir)
        store.raw_path = store.output_dir / "imu_raw.csv"
        store.notifications_path = store.output_dir / "imu_notifications.csv"
        store.quality_path = store.output_dir / "quality_log.json"
        if not store.raw_path.exists() or not store.notifications_path.exists():
            raise FileNotFoundError(
                f"无法续接：{store.output_dir} 中缺少 imu_raw.csv 或 imu_notifications.csv"
            )

        def _check_and_count(path: Path, expected_columns: list[str]) -> int:
            with open(path, "r", encoding="utf-8", newline="") as fh:
                reader = csv.reader(fh)
                header = next(reader, None)
                if header != expected_columns:
                    raise ValueError(f"{path.name} 表头与当前版本不匹配，拒绝续写")
                return sum(1 for _ in reader)

        store.sample_rows_written = _check_and_count(store.raw_path, RAW_COLUMNS)
        store.notification_rows_written = _check_and_count(
            store.notifications_path, NOTIFICATION_COLUMNS
        )
        store._raw_file = open(store.raw_path, "a", encoding="utf-8", newline="")
        store._notif_file = open(store.notifications_path, "a", encoding="utf-8", newline="")
        store._raw_writer = csv.writer(store._raw_file)
        store._notif_writer = csv.writer(store._notif_file)
        store._closed = False
        return store

    @property
    def is_closed(self) -> bool:
        return self._closed

    def write_notification(
        self,
        notification_id: int,
        receive_monotonic_ns: int,
        receive_utc: str,
        data: bytes,
    ) -> None:
        if self._closed:
            raise RuntimeError("CaptureStore 已关闭，不能继续写入")
        self._notif_writer.writerow(
            [
                notification_id,
                receive_monotonic_ns,
                receive_utc,
                len(data),
                _join_hex_spaced(data),
            ]
        )
        self.notification_rows_written += 1

    def write_sample(
        self,
        sample_id: int,
        notification_id: int,
        frame_index_in_notification: int,
        receive_monotonic_ns: int,
        receive_utc: str,
        *,
        ax_g: float,
        ay_g: float,
        az_g: float,
        wx_deg_s: float,
        wy_deg_s: float,
        wz_deg_s: float,
        roll_deg: float,
        pitch_deg: float,
        yaw_deg: float,
    ) -> None:
        if self._closed:
            raise RuntimeError("CaptureStore 已关闭，不能继续写入")
        self._raw_writer.writerow(
            [
                sample_id,
                notification_id,
                receive_monotonic_ns,
                receive_utc,
                _fmt_float(ax_g),
                _fmt_float(ay_g),
                _fmt_float(az_g),
                _fmt_float(wx_deg_s),
                _fmt_float(wy_deg_s),
                _fmt_float(wz_deg_s),
                _fmt_float(roll_deg),
                _fmt_float(pitch_deg),
                _fmt_float(yaw_deg),
                frame_index_in_notification,
            ]
        )
        self.sample_rows_written += 1

    def write_quality_log(self, payload: dict[str, Any]) -> None:
        """原子写入 quality_log.json（先写临时文件再替换）。"""
        if self._closed:
            raise RuntimeError("CaptureStore 已关闭，不能继续写入")
        tmp_path = self.output_dir / "quality_log.json.tmp"
        with open(tmp_path, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
        os.replace(tmp_path, self.quality_path)

    def flush(self) -> None:
        if self._closed:
            return
        self._raw_file.flush()
        self._notif_file.flush()

    def close(self) -> None:
        if self._closed:
            return
        try:
            self._raw_file.flush()
            self._notif_file.flush()
        finally:
            self._raw_file.close()
            self._notif_file.close()
            self._closed = True
