"""阶段 1 会话/文件保存测试（全部使用合成数据，写入临时目录，不依赖硬件）。"""

from __future__ import annotations

import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from balance_collector.commands import UNLOCK_COMMAND  # noqa: E402
from balance_collector.session import AcquisitionSession  # noqa: E402
from balance_collector.simulator import (  # noqa: E402
    encode_motion_frame,
    encode_register_frame,
)
from balance_collector.storage import (  # noqa: E402
    NOTIFICATION_COLUMNS,
    RAW_COLUMNS,
    CaptureStore,
)

START_UTC = "2026-01-01T00:00:00.000000+00:00"


def _read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with open(path, "r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        fieldnames = list(reader.fieldnames or [])
        rows = list(reader)
    return fieldnames, rows


class TestSessionStorage(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _make_session(self, name: str = "run1", **kwargs) -> tuple[AcquisitionSession, Path]:
        out_dir = self.tmp_path / name
        store = CaptureStore(out_dir)
        session = AcquisitionSession(
            store,
            start_monotonic_ns=0,
            start_utc=START_UTC,
            device_info={"name": "WT-TEST", "address": "AA:BB:CC:DD:EE:FF"},
            **kwargs,
        )
        return session, out_dir

    def test_full_save_csv_and_quality_log(self):
        session, out_dir = self._make_session()

        # 30 个通知，每个 1 帧，10Hz（间隔 100ms），起始 1.0s
        for i in range(30):
            ns = 1_000_000_000 + i * 100_000_000
            frame = encode_motion_frame(ax_g=0.01 * i, ay_g=-0.02, az_g=1.0, yaw_deg=1.0 * i)
            session.on_notification(
                frame,
                receive_monotonic_ns=ns,
                receive_utc=f"2026-01-01T00:00:01.{i:06d}+00:00",
            )

        session.flush()
        # flush 后应有中间质量日志，且 is_final 为 False
        mid = json.loads((out_dir / "quality_log.json").read_text(encoding="utf-8"))
        self.assertFalse(mid["is_final"])
        self.assertEqual(mid["counts"]["valid_samples"], 30)
        self.assertEqual(mid["counts"]["notifications"], 30)

        payload = session.finish(
            "completed",
            note="达到设定时长",
            end_monotonic_ns=4_000_000_000,
            end_utc="2026-01-01T00:00:04.000000+00:00",
        )
        self.assertTrue(session.ended)
        self.assertTrue(session.store.is_closed)

        # imu_raw.csv
        raw_path = out_dir / "imu_raw.csv"
        self.assertTrue(raw_path.exists())
        raw_header, raw_rows = _read_csv(raw_path)
        self.assertEqual(raw_header, RAW_COLUMNS)
        self.assertEqual(len(raw_rows), 30)
        self.assertEqual([int(r["sample_id"]) for r in raw_rows], list(range(1, 31)))
        self.assertEqual([int(r["notification_id"]) for r in raw_rows], list(range(1, 31)))
        self.assertEqual(
            [int(r["receive_monotonic_ns"]) for r in raw_rows],
            [1_000_000_000 + i * 100_000_000 for i in range(30)],
        )
        self.assertAlmostEqual(float(raw_rows[10]["ax_g"]), 0.1, places=3)
        self.assertAlmostEqual(float(raw_rows[10]["ay_g"]), -0.02, delta=0.001)
        self.assertAlmostEqual(float(raw_rows[10]["az_g"]), 1.0, places=3)
        self.assertAlmostEqual(float(raw_rows[10]["yaw_deg"]), 10.0, delta=0.01)
        self.assertEqual([int(r["frame_index_in_notification"]) for r in raw_rows], [0] * 30)
        self.assertEqual(raw_rows[0]["receive_utc"], "2026-01-01T00:00:01.000000+00:00")

        # imu_notifications.csv
        notif_header, notif_rows = _read_csv(out_dir / "imu_notifications.csv")
        self.assertEqual(notif_header, NOTIFICATION_COLUMNS)
        self.assertEqual(len(notif_rows), 30)
        self.assertEqual(int(notif_rows[0]["notification_id"]), 1)
        self.assertEqual(int(notif_rows[0]["byte_length"]), 20)
        expected_hex = " ".join(f"{b:02X}" for b in encode_motion_frame(ay_g=-0.02, az_g=1.0))
        self.assertEqual(notif_rows[0]["hex_data"], expected_hex)

        # quality_log.json
        quality = json.loads((out_dir / "quality_log.json").read_text(encoding="utf-8"))
        self.assertEqual(quality, payload)
        self.assertEqual(quality["schema_version"], "1.0")
        self.assertEqual(quality["status"], "completed")
        self.assertTrue(quality["is_final"])
        self.assertEqual(quality["data_source"], "real_device")
        self.assertEqual(quality["counts"]["notifications"], 30)
        self.assertEqual(quality["counts"]["valid_samples"], 30)
        self.assertEqual(quality["counts"]["parse_anomalies"], 0)
        self.assertEqual(quality["counts"]["sample_rows_written"], 30)
        self.assertEqual(quality["counts"]["notification_rows_written"], 30)
        self.assertEqual(quality["counts"]["notification_bytes"], 600)
        self.assertAlmostEqual(quality["measured"]["average_valid_sample_rate_hz"], 10.0, places=3)
        self.assertAlmostEqual(quality["measured"]["average_valid_sample_interval_ms"], 100.0, places=3)
        self.assertAlmostEqual(quality["measured"]["max_notification_gap_s"], 0.1, places=6)
        self.assertAlmostEqual(quality["measured"]["max_valid_sample_gap_s"], 0.1, places=6)
        self.assertEqual(quality["measured"]["long_notification_gaps"], [])
        self.assertEqual(quality["start"]["monotonic_ns"], 0)
        self.assertEqual(quality["end"]["monotonic_ns"], 4_000_000_000)
        self.assertAlmostEqual(quality["duration_s"], 4.0, places=6)
        self.assertIsNone(quality["rate_configuration"]["configured_rate_hz"])
        self.assertEqual(quality["rate_configuration"]["source"], "unchanged_device_default")
        self.assertEqual(quality["disconnects"], [])
        self.assertEqual(quality["commands"], [])
        self.assertIn("time_base_note", quality)

    def test_multi_frame_anomalies_and_no_fake_rows(self):
        session, out_dir = self._make_session("run_anomalies")
        f1 = encode_motion_frame(ax_g=0.1, az_g=1.0)
        f2 = encode_motion_frame(ax_g=0.2, az_g=1.0)
        # 通知 1：同一通知两帧
        session.on_notification(f1 + f2, receive_monotonic_ns=1_000_000_000)
        # 通知 2：噪声字节
        session.on_notification(b"\x00\x01", receive_monotonic_ns=1_100_000_000)
        # 通知 3：寄存器回读帧（不计入运动样本）
        reg = encode_register_frame(0x3A, [1, 2, 3, 4, 5, 6, 7, 8])
        session.on_notification(reg, receive_monotonic_ns=1_200_000_000)
        # 通知 4：不完整帧，结束时应记录异常
        session.on_notification(f1[:10], receive_monotonic_ns=1_300_000_000)

        payload = session.finish("completed", end_monotonic_ns=1_400_000_000)

        _, raw_rows = _read_csv(out_dir / "imu_raw.csv")
        self.assertEqual(len(raw_rows), 2)
        self.assertEqual([int(r["frame_index_in_notification"]) for r in raw_rows], [0, 1])
        self.assertEqual([int(r["notification_id"]) for r in raw_rows], [1, 1])
        self.assertAlmostEqual(float(raw_rows[0]["ax_g"]), 0.1, places=3)
        self.assertAlmostEqual(float(raw_rows[1]["ax_g"]), 0.2, places=3)

        _, notif_rows = _read_csv(out_dir / "imu_notifications.csv")
        self.assertEqual(len(notif_rows), 4)
        self.assertEqual(notif_rows[1]["hex_data"], "00 01")
        self.assertEqual(int(notif_rows[1]["byte_length"]), 2)

        self.assertEqual(payload["counts"]["notifications"], 4)
        self.assertEqual(payload["counts"]["valid_samples"], 2)
        self.assertEqual(payload["counts"]["register_frames"], 1)
        self.assertEqual(payload["counts"]["parse_anomalies"], 2)
        anomaly_types = [a["anomaly_type"] for a in payload["parse_anomalies"]]
        self.assertEqual(anomaly_types, ["unexpected_bytes", "incomplete_frame"])
        self.assertEqual(payload["parse_anomalies"][0]["notification_id"], 2)
        self.assertIsNone(payload["parse_anomalies"][1]["notification_id"])
        self.assertEqual(payload["measured"]["valid_samples_per_notification"], 0.5)

    def test_long_gap_disconnect_and_commands(self):
        session, out_dir = self._make_session(
            "run_gaps",
            configured_rate_hz=50,
            rate_configuration="command_sent",
            prior_commands=[
                {
                    "purpose": "解锁",
                    "hex": "FF AA 69 88 B5",
                    "success": True,
                    "error": None,
                    "monotonic_ns": -500_000_000,
                    "utc_time": "2025-12-31T23:59:59.500000+00:00",
                }
            ],
        )
        for ns in (1_000_000_000, 1_100_000_000, 4_000_000_000):
            session.on_notification(encode_motion_frame(az_g=1.0), receive_monotonic_ns=ns)

        session.record_disconnect("测试断连", monotonic_ns=4_100_000_000, utc_time="2026-01-01T00:00:04.1+00:00")
        session.record_command("解锁", UNLOCK_COMMAND, True, monotonic_ns=4_150_000_000)
        payload = session.finish("disconnected", note="测试断连", end_monotonic_ns=4_200_000_000)

        measured = payload["measured"]
        self.assertAlmostEqual(measured["max_notification_gap_s"], 2.9, places=6)
        self.assertAlmostEqual(measured["max_valid_sample_gap_s"], 2.9, places=6)
        self.assertEqual(len(measured["long_notification_gaps"]), 1)
        gap = measured["long_notification_gaps"][0]
        self.assertAlmostEqual(gap["duration_s"], 2.9, places=6)
        self.assertEqual(gap["previous_notification_id"], 2)
        self.assertEqual(gap["notification_id"], 3)

        self.assertEqual(len(payload["disconnects"]), 1)
        self.assertEqual(payload["disconnects"][0]["note"], "测试断连")
        self.assertEqual(payload["status"], "disconnected")
        self.assertEqual(payload["rate_configuration"]["configured_rate_hz"], 50)
        self.assertEqual(payload["rate_configuration"]["source"], "command_sent")

        self.assertEqual(len(payload["commands"]), 2)
        self.assertTrue(payload["commands"][0]["before_recording_start"])
        self.assertAlmostEqual(payload["commands"][0]["elapsed_s"], -0.5, places=6)
        self.assertEqual(payload["commands"][1]["hex"], "FF AA 69 88 B5")
        self.assertFalse(payload["commands"][1]["before_recording_start"])

    def test_cannot_write_after_finish(self):
        session, _ = self._make_session("run_closed")
        session.finish("completed", end_monotonic_ns=1_000_000)
        with self.assertRaises(RuntimeError):
            session.on_notification(encode_motion_frame(), receive_monotonic_ns=2_000_000_000)

    def test_stream_existing_directory_is_not_overwritten(self):
        target = self.tmp_path / "existing"
        target.mkdir()
        (target / "imu_raw.csv").write_text("keep", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            CaptureStore(target)
        self.assertEqual((target / "imu_raw.csv").read_text(encoding="utf-8"), "keep")

    def test_prepare_output_dir_refuses_existing_and_default_unique(self):
        from balance_collector import cli

        existing = self.tmp_path / "already"
        existing.mkdir()
        with self.assertRaises(FileExistsError):
            cli._prepare_output_dir(str(existing))

        new_path = cli._prepare_output_dir(str(self.tmp_path / "new_dir"))
        self.assertEqual(new_path, self.tmp_path / "new_dir")
        self.assertFalse(new_path.exists())

        # 默认目录：同名已存在时应自动追加后缀，不覆盖
        fake_parent = self.tmp_path / "default_root"
        old_default = cli.DEFAULT_DATA_DIR
        try:
            cli.DEFAULT_DATA_DIR = fake_parent
            first = cli._prepare_output_dir(None)
            first.mkdir()
            second = cli._prepare_output_dir(None)
            self.assertNotEqual(first, second)
            self.assertTrue(second.name.startswith(first.name))
        finally:
            cli.DEFAULT_DATA_DIR = old_default


if __name__ == "__main__":
    unittest.main()
