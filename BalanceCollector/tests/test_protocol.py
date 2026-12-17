"""阶段 1 协议解析独立模拟测试（全部使用合成数据，不依赖硬件）。"""

from __future__ import annotations

import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from balance_collector.commands import (  # noqa: E402
    SAVE_COMMAND,
    UNLOCK_COMMAND,
    build_set_rate_command,
)
from balance_collector.protocol import (  # noqa: E402
    MotionStreamParser,
    ProtocolError,
    decode_int16_le,
    parse_motion_frame,
)
from balance_collector.simulator import (  # noqa: E402
    encode_motion_frame,
    encode_motion_frame_raw,
    encode_register_frame,
)


class TestScalingAndDecoding(unittest.TestCase):
    def test_decode_int16_le_positive_and_negative(self):
        self.assertEqual(decode_int16_le(0x00, 0x40), 16384)
        self.assertEqual(decode_int16_le(0x00, 0xC0), -16384)
        self.assertEqual(decode_int16_le(0xFF, 0xFF), -1)
        self.assertEqual(decode_int16_le(0x00, 0x80), -32768)
        self.assertEqual(decode_int16_le(0xFF, 0x7F), 32767)

    def test_frame_axis_order_sign_and_scaling(self):
        raw_values = [16384, -16384, 8192, -32768, 32767, -16384, 16384, -16384, 8192]
        frame = encode_motion_frame_raw(raw_values)
        self.assertEqual(len(frame), 20)
        self.assertEqual(frame[:2], b"\x55\x61")
        # 手动验证小端布局：AXL=0x00, AXH=0x40
        self.assertEqual(frame[2], 0x00)
        self.assertEqual(frame[3], 0x40)

        sample = parse_motion_frame(frame)
        self.assertAlmostEqual(sample.ax_g, 8.0, places=9)
        self.assertAlmostEqual(sample.ay_g, -8.0, places=9)
        self.assertAlmostEqual(sample.az_g, 4.0, places=9)
        self.assertAlmostEqual(sample.wx_deg_s, -2000.0, places=9)
        self.assertAlmostEqual(sample.wy_deg_s, 32767 / 32768 * 2000, places=9)
        self.assertAlmostEqual(sample.wz_deg_s, -1000.0, places=9)
        self.assertAlmostEqual(sample.roll_deg, 90.0, places=9)
        self.assertAlmostEqual(sample.pitch_deg, -90.0, places=9)
        self.assertAlmostEqual(sample.yaw_deg, 45.0, places=9)

    def test_gyro_axes_use_their_own_bytes(self):
        # 文档中 WY、WZ 公式疑似复制了 WX 字节；验证解析器各轴独立
        frame = encode_motion_frame_raw([0, 0, 3277, 100, 200, 300, 100, 200, 300])
        sample = parse_motion_frame(frame)
        self.assertAlmostEqual(sample.wx_deg_s, 100 / 32768 * 2000, places=9)
        self.assertAlmostEqual(sample.wy_deg_s, 200 / 32768 * 2000, places=9)
        self.assertAlmostEqual(sample.wz_deg_s, 300 / 32768 * 2000, places=9)
        self.assertAlmostEqual(sample.roll_deg, 100 / 32768 * 180, places=9)
        self.assertAlmostEqual(sample.pitch_deg, 200 / 32768 * 180, places=9)
        self.assertAlmostEqual(sample.yaw_deg, 300 / 32768 * 180, places=9)
        self.assertAlmostEqual(sample.az_g, 3277 / 32768 * 16, places=9)

    def test_encode_physical_roundtrip(self):
        frame = encode_motion_frame(
            ax_g=0.5,
            ay_g=-0.5,
            az_g=1.0,
            wx_deg_s=10.0,
            wy_deg_s=-20.0,
            wz_deg_s=30.0,
            roll_deg=5.0,
            pitch_deg=-5.0,
            yaw_deg=180.0,
        )
        sample = parse_motion_frame(frame)
        self.assertAlmostEqual(sample.ax_g, 0.5, places=3)
        self.assertAlmostEqual(sample.ay_g, -0.5, places=3)
        self.assertAlmostEqual(sample.az_g, 1.0, places=3)
        # 量化误差：加速度 0.0005 g/LSB，角速度约 0.061 (deg/s)/LSB，角度约 0.0055 deg/LSB
        self.assertAlmostEqual(sample.wx_deg_s, 10.0, delta=0.07)
        self.assertAlmostEqual(sample.wy_deg_s, -20.0, delta=0.07)
        self.assertAlmostEqual(sample.wz_deg_s, 30.0, delta=0.07)
        self.assertAlmostEqual(sample.roll_deg, 5.0, delta=0.01)
        self.assertAlmostEqual(sample.pitch_deg, -5.0, delta=0.01)
        self.assertAlmostEqual(sample.yaw_deg, 180.0, delta=0.01)
        self.assertAlmostEqual(sample.acceleration_norm_g(), (0.25 + 0.25 + 1.0) ** 0.5, places=3)

    def test_parse_motion_frame_rejects_bad_header_or_length(self):
        valid = encode_motion_frame()
        with self.assertRaises(ProtocolError):
            parse_motion_frame(valid[:-1])
        bad = bytearray(valid)
        bad[1] = 0x71
        with self.assertRaises(ProtocolError):
            parse_motion_frame(bytes(bad))
        bad = bytearray(valid)
        bad[0] = 0x56
        with self.assertRaises(ProtocolError):
            parse_motion_frame(bytes(bad))


class TestStreamParser(unittest.TestCase):
    def test_single_frame_notification(self):
        parser = MotionStreamParser()
        frame = encode_motion_frame(az_g=1.0)
        res = parser.feed(frame, notification_id=1)
        self.assertEqual(len(res.frames), 1)
        self.assertEqual(res.frames[0].frame_index_in_notification, 0)
        self.assertEqual(res.frames[0].raw_frame, frame)
        self.assertAlmostEqual(res.frames[0].sample.az_g, 1.0, places=3)
        self.assertEqual(res.anomalies, [])
        self.assertEqual(res.register_frames, [])

    def test_multiple_frames_in_one_notification(self):
        parser = MotionStreamParser()
        frames_in = [encode_motion_frame(ax_g=0.1 * i, az_g=1.0) for i in range(3)]
        res = parser.feed(b"".join(frames_in), notification_id=7)
        self.assertEqual(len(res.frames), 3)
        self.assertEqual([f.frame_index_in_notification for f in res.frames], [0, 1, 2])
        for i, parsed in enumerate(res.frames):
            self.assertAlmostEqual(parsed.sample.ax_g, 0.1 * i, places=3)
        self.assertEqual(res.anomalies, [])
        self.assertEqual(parser.buffered_bytes, 0)

    def test_frame_split_across_notifications(self):
        parser = MotionStreamParser()
        frame = encode_motion_frame(ax_g=0.25, az_g=-1.0, yaw_deg=-30.0)
        first = parser.feed(frame[:7], notification_id=1)
        self.assertEqual(first.frames, [])
        self.assertEqual(first.anomalies, [])
        self.assertEqual(parser.buffered_bytes, 7)
        second = parser.feed(frame[7:], notification_id=2)
        self.assertEqual(len(second.frames), 1)
        self.assertEqual(second.frames[0].raw_frame, frame)
        self.assertAlmostEqual(second.frames[0].sample.ax_g, 0.25, places=3)
        self.assertAlmostEqual(second.frames[0].sample.yaw_deg, -30.0, places=2)
        self.assertEqual(parser.buffered_bytes, 0)

    def test_frame_split_byte_by_byte(self):
        parser = MotionStreamParser()
        frame = encode_motion_frame(ay_g=-0.5, az_g=1.0)
        frames = []
        for idx, byte in enumerate(frame):
            res = parser.feed(bytes([byte]), notification_id=idx + 1)
            frames.extend(res.frames)
            self.assertEqual(res.anomalies, [])
        self.assertEqual(len(frames), 1)
        self.assertAlmostEqual(frames[0].sample.ay_g, -0.5, places=3)

    def test_payload_containing_55_61_is_not_treated_as_new_frame(self):
        parser = MotionStreamParser()
        # 第一个 int16 = 0x6155，其小端字节恰为 55 61
        raw_values = [0x6155, 0x5561, 0x6155, 0x5561, 0x6155, 0x5561, 0x6155, 0x5561, 0x6155]
        frame = encode_motion_frame_raw(raw_values)
        self.assertIn(b"\x55\x61", frame[2:])
        res = parser.feed(frame, notification_id=1)
        self.assertEqual(len(res.frames), 1)
        self.assertEqual(res.anomalies, [])
        self.assertEqual(len(res.frames[0].raw_frame), 20)
        self.assertAlmostEqual(res.frames[0].sample.ax_g, 0x6155 / 32768 * 16, places=9)

        # 同样载荷连续两帧
        res2 = parser.feed(frame + frame, notification_id=2)
        self.assertEqual(len(res2.frames), 2)
        self.assertEqual([f.frame_index_in_notification for f in res2.frames], [0, 1])

    def test_noise_resync_and_anomaly_records(self):
        parser = MotionStreamParser()
        frame1 = encode_motion_frame(az_g=1.0)
        frame2 = encode_motion_frame(az_g=2.0)
        data = b"\x00\x11" + frame1 + b"\x55\x00" + frame2
        res = parser.feed(data, notification_id=3)
        self.assertEqual(len(res.frames), 2)
        self.assertAlmostEqual(res.frames[0].sample.az_g, 1.0, places=2)
        self.assertAlmostEqual(res.frames[1].sample.az_g, 2.0, places=2)
        types = [a.anomaly_type for a in res.anomalies]
        self.assertEqual(types.count("unexpected_bytes"), 2)
        self.assertEqual(types.count("unknown_flag"), 1)
        # 跳过 00 11 后帧偏移为 2
        self.assertEqual(res.frames[0].raw_frame, frame1)

    def test_register_frame_is_not_motion_sample(self):
        parser = MotionStreamParser()
        reg = encode_register_frame(0x3A, [360, 105, 122, 0, 0, 0, 0, 0])
        motion = encode_motion_frame(az_g=1.0)
        res = parser.feed(reg + motion, notification_id=4)
        self.assertEqual(len(res.register_frames), 1)
        self.assertEqual(res.register_frames[0], reg)
        self.assertEqual(len(res.frames), 1)
        self.assertEqual(res.frames[0].raw_frame, motion)
        self.assertEqual(res.anomalies, [])

    def test_incomplete_frame_reported_on_finish(self):
        parser = MotionStreamParser()
        partial = encode_motion_frame()[:6]
        res = parser.feed(partial, notification_id=9)
        self.assertEqual(res.frames, [])
        self.assertEqual(res.anomalies, [])
        tail = parser.finish()
        self.assertEqual(tail.frames, [])
        self.assertEqual(len(tail.anomalies), 1)
        self.assertEqual(tail.anomalies[0].anomaly_type, "incomplete_frame")
        self.assertIn("6", tail.anomalies[0].detail)
        self.assertEqual(parser.finish().anomalies, [])
        self.assertEqual(parser.buffered_bytes, 0)

    def test_single_55_byte_leftover_on_finish(self):
        parser = MotionStreamParser()
        parser.feed(b"\x55", notification_id=1)
        tail = parser.finish()
        self.assertEqual(len(tail.anomalies), 1)
        self.assertEqual(tail.anomalies[0].anomaly_type, "incomplete_header")

    def test_empty_notification_is_anomaly(self):
        parser = MotionStreamParser()
        res = parser.feed(b"", notification_id=1)
        self.assertEqual(res.anomalies[0].anomaly_type, "empty_notification")

    def test_register_frame_incomplete_is_not_parsed_as_motion(self):
        parser = MotionStreamParser()
        reg = encode_register_frame(0x2E, [0] * 8)
        res = parser.feed(reg[:10], notification_id=5)
        self.assertEqual(res.frames, [])
        self.assertEqual(res.register_frames, [])
        tail = parser.finish()
        self.assertEqual(len(tail.anomalies), 1)
        self.assertEqual(tail.anomalies[0].anomaly_type, "incomplete_frame")


class TestCommands(unittest.TestCase):
    def test_constant_commands(self):
        self.assertEqual(UNLOCK_COMMAND, bytes.fromhex("FF AA 69 88 B5"))
        self.assertEqual(SAVE_COMMAND, bytes.fromhex("FF AA 00 00 00"))

    def test_rate_commands(self):
        self.assertEqual(build_set_rate_command(10), bytes.fromhex("FF AA 03 06 00"))
        self.assertEqual(build_set_rate_command(50), bytes.fromhex("FF AA 03 08 00"))
        self.assertEqual(build_set_rate_command(100), bytes.fromhex("FF AA 03 09 00"))
        with self.assertRaises(ValueError):
            build_set_rate_command(200)


if __name__ == "__main__":
    unittest.main()
