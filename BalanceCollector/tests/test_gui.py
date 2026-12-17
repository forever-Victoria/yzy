"""阶段 3 GUI 离线冒烟测试（QT_QPA_PLATFORM=offscreen，不弹真实窗口，不连真实设备）。"""

from __future__ import annotations

import csv
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtWidgets import QApplication  # noqa: E402

from balance_collector import gui as gui_module  # noqa: E402
from balance_collector.gui import MainWindow  # noqa: E402
from balance_collector.simulator import encode_motion_frame  # noqa: E402
from balance_collector.workflow import (  # noqa: E402
    STATE_AWAITING_SYNC_END,
    STATE_AWAITING_SYNC_START,
    STATE_AWAITING_VIDEO_START,
    STATE_AWAITING_VIDEO_STOP,
    STATE_COMPLETED,
    STATE_TRIAL_JUMPING,
    STATE_TRIAL_READY,
    STATE_TRIAL_RELEASE_PROMPTED,
)


_REAL_MB = gui_module.QMessageBox


class FakeMessageBox:
    """拦截 QMessageBox 静态方法，避免离屏测试阻塞。"""

    messages: list[tuple[str, str, str]] = []

    class StandardButton:
        Yes = _REAL_MB.StandardButton.Yes
        No = _REAL_MB.StandardButton.No
        Ok = _REAL_MB.StandardButton.Ok

    @classmethod
    def information(cls, _parent, title, text, *args, **kwargs):
        cls.messages.append(("info", title, text))
        return cls.StandardButton.Ok

    @classmethod
    def warning(cls, _parent, title, text, *args, **kwargs):
        cls.messages.append(("warning", title, text))
        return cls.StandardButton.Ok

    @classmethod
    def question(cls, _parent, title, text, *args, **kwargs):
        cls.messages.append(("question", title, text))
        return cls.StandardButton.Yes


class GuiTestBase(unittest.TestCase):
    _app: QApplication | None = None

    @classmethod
    def setUpClass(cls) -> None:
        if QApplication.instance() is None:
            cls._app = QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self._old_data = gui_module.DATA_DIR
        self._old_sim = gui_module.SIMULATION_DIR
        self._old_mb = gui_module.QMessageBox
        gui_module.DATA_DIR = self.tmp_path / "data"
        gui_module.SIMULATION_DIR = gui_module.DATA_DIR / "simulation"
        gui_module.QMessageBox = FakeMessageBox  # type: ignore[assignment]
        FakeMessageBox.messages = []
        self.win = MainWindow()
        self.win.sim_timer.stop()
        self.win.ui_timer.stop()
        self.win.flush_timer.stop()
        self.win.sound_check.setChecked(False)

    def tearDown(self) -> None:
        wf = self.win.workflow
        if wf is not None and not wf.ended:
            try:
                wf.abort("测试清理", emergency=False)
            except Exception:
                pass
        if wf is not None:
            try:
                wf.close()
            except Exception:
                pass
        self.win.sim_timer.stop()
        self.win.ui_timer.stop()
        self.win.flush_timer.stop()
        self.win.ble.shutdown()
        self.win.deleteLater()
        gui_module.QMessageBox = self._old_mb
        gui_module.DATA_DIR = self._old_data
        gui_module.SIMULATION_DIR = self._old_sim
        self._tmp.cleanup()

    def _switch_to_sim(self) -> None:
        self.win.radio_sim.setChecked(True)
        self.win.sim_timer.stop()
        self.assertEqual(self.win.mode, "sim")
        self.assertEqual(self.win.workflow, None)

    def _create_sim_block(self, *, trials: int = 1) -> None:
        w = self.win
        w.subject_id_combo.setCurrentText("S01")
        w.height_spin.setValue(175.0)
        w.left_leg_spin.setValue(85.0)
        w.right_leg_spin.setValue(86.0)
        w.support_leg_combo.setCurrentIndex(0)  # L
        w.ratio_combo.setCurrentIndex(0)  # 50%
        w.expected_trials_spin.setValue(trials)
        w._update_target_preview()
        self.assertIn("42.50", w.lbl_calc_target.text())
        w._on_create_block()
        self.assertIsNotNone(w.workflow)
        FakeMessageBox.messages.clear()

    def test_sim_mode_full_single_trial_flow_through_gui(self):
        w = self.win
        self._switch_to_sim()
        self.assertIn("SIMULATED", w.mode_badge.text())
        self._create_sim_block(trials=1)
        wf = w.workflow
        assert wf is not None
        self.assertEqual(wf.block_id, "S01_B01")
        self.assertEqual(wf.recording_order, 1)
        self.assertIn(str(wf.imu_dir), w.lbl_imu_path.text())
        self.assertIn(str(wf.video_dir), w.lbl_video_path.text())
        self.assertIn("#1", w.lbl_recording_order.text())
        self.assertTrue(wf.video_dir.is_dir() and not any(wf.video_dir.iterdir()))

        # 缩短计时以便快速测试（真实默认仍为 5s / 10s）
        wf.min_hold_after_landing_s = 0.05
        wf.min_rest_s = 0.05

        # 开始采集
        w._on_start_block()
        self.assertEqual(wf.state, STATE_AWAITING_VIDEO_START)
        self.assertIn("请开始录制视频", w.lbl_prompt.text())
        w._refresh_ui()
        self.assertTrue(w.btn_start.isEnabled() is False)
        self.assertTrue(w.btn_video_started.isEnabled())
        self.assertFalse(w.btn_ready.isEnabled())

        # 模拟数据持续注入（每 tick 4 帧）
        for _ in range(4):
            w._sim_tick()
        self.assertEqual(w.preview_sample_count, 16)
        self.assertEqual(wf.session.sample_count, 16)
        self.assertEqual(len(w.history["az_g"]), 16)
        w._refresh_ui()
        self.assertIn("实时样本 16", w.lbl_stats_samples.text())
        self.assertIn("Hz", w.lbl_stats_rate.text())
        self.assertNotIn("—", w.lbl_stats_rate.text())
        self.assertNotEqual(w.lbl_imu_acc.text(), "加速度(g)：—")
        self.assertIn("保存中", w.lbl_stats_save.text())
        self.assertIn("本组时长", w.lbl_stats_duration.text())
        w._flush_tick()
        self.assertNotEqual(w._last_flush_text, "—")

        # 视频确认 -> 同步动作 -> 准备 -> 跳跃
        w._on_video_started()
        self.assertEqual(wf.state, STATE_AWAITING_SYNC_START)
        self.assertIn("轻微前倾", w.lbl_prompt.text())
        w._refresh_ui()
        self.assertTrue(w.btn_sync_start_done.isEnabled())
        self.assertFalse(w.btn_video_started.isEnabled())

        w._on_sync_start_done()
        self.assertEqual(wf.state, STATE_TRIAL_READY)
        self.assertIn("第 1/1 次：请准备", w.lbl_prompt.text())
        w._refresh_ui()
        self.assertTrue(w.btn_ready.isEnabled())

        w._on_ready()
        self.assertEqual(wf.state, STATE_TRIAL_JUMPING)
        self.assertIn("请向前跳跃", w.lbl_prompt.text())
        w._refresh_ui()
        self.assertTrue(w.btn_landing.isEnabled())
        # 未标记落地时核心允许放行但会在备注中说明不能确认落地后满 5 秒
        self.assertTrue(w.btn_release.isEnabled())
        self.assertIn("尚未标记落地", w.lbl_hint.text())
        self.assertTrue(w.btn_force_release.isEnabled())

        # 落地标记与保持计时
        w._on_mark_landing()
        self.assertTrue(wf.landing_marked)
        w._refresh_ui()
        self.assertFalse(w.btn_landing.isEnabled())
        self.assertFalse(w.btn_release.isEnabled())
        self.assertIn("还需", w.lbl_hint.text())
        time.sleep(0.08)
        w._refresh_ui()
        self.assertTrue(w.btn_release.isEnabled())
        self.assertIn("可以点击“可以放脚，休息”", w.lbl_hint.text())

        w._on_release()
        self.assertEqual(wf.state, STATE_TRIAL_RELEASE_PROMPTED)
        self.assertIn("可以放脚", w.lbl_prompt.text())
        w._refresh_ui()
        self.assertTrue(w.btn_trial_end.isEnabled())

        # 填写本次情况（多项）并保存
        w.outcome_checks["normal_complete"].setChecked(True)
        w.trial_note_edit.setText("GUI 冒烟测试")
        w._on_trial_end()
        self.assertEqual(wf.state, STATE_AWAITING_SYNC_END)
        self.assertIn("再次轻微前倾", w.lbl_prompt.text())
        self.assertEqual(wf.completed_trials, 1)
        self.assertFalse(w.outcome_checks["normal_complete"].isChecked())
        self.assertEqual(w.trial_note_edit.text(), "")
        with open(wf.block_dir / "trials.csv", encoding="utf-8", newline="") as fh:
            trials = list(csv.DictReader(fh))
        self.assertEqual(len(trials), 1)
        self.assertEqual(trials[0]["outcomes"], "normal_complete")
        self.assertEqual(trials[0]["operator_note"], "GUI 冒烟测试")

        # 结束同步动作 -> 停止视频 -> 保存完成
        w._on_sync_end_done()
        self.assertEqual(wf.state, STATE_AWAITING_VIDEO_STOP)
        self.assertIn("请停止录制视频", w.lbl_prompt.text())
        w._refresh_ui()
        self.assertTrue(w.btn_video_stopped.isEnabled())

        for _ in range(2):
            w._sim_tick()  # 采集结束前仍继续注入
        w._on_video_stopped()
        self.assertEqual(wf.state, STATE_COMPLETED)
        self.assertTrue(wf.ended)
        self.assertIn("本组采集完成", w.lbl_prompt.text())
        w._refresh_ui()
        self.assertIn("已保存并关闭", w.lbl_stats_save.text())
        self.assertFalse(w.btn_start.isEnabled())
        self.assertFalse(w.btn_emergency.isEnabled())
        self.assertTrue(w.btn_create_block.isEnabled())
        self.assertTrue(any("本组正常完成" in m[1] for m in FakeMessageBox.messages))
        self.assertEqual(list(wf.video_dir.iterdir()), [])
        # 模拟数据只在 data/simulation 下
        self.assertTrue(str(wf.block_dir).startswith(str(self.tmp_path / "data" / "simulation")))
        quality = json.loads((wf.imu_dir / "quality_log.json").read_text(encoding="utf-8"))
        self.assertEqual(quality["mode"], "simulated")
        self.assertEqual(quality["data_source"], "simulated")
        self.assertEqual(quality["status"], "completed")
        self.assertGreater(quality["counts"]["valid_samples"], 0)
        with open(self.tmp_path / "data" / "simulation" / "recording_index.csv", encoding="utf-8", newline="") as fh:
            idx = list(csv.DictReader(fh))
        self.assertEqual(idx[0]["status"], "completed")
        self.assertEqual(idx[0]["data_source"], "simulated")
        self.assertFalse((self.tmp_path / "data" / "formal").exists())
        self.assertFalse((self.tmp_path / "data" / "recording_index.csv").exists())

        # 无视频文件仍可创建下一组
        w._on_create_block()
        self.assertIsNotNone(w.workflow)
        self.assertEqual(w.workflow.block_id, "S01_B02")
        self.assertEqual(w.workflow.recording_order, 2)
        self.assertEqual(list(w.workflow.video_dir.iterdir()), [])

    def test_gui_pause_resume_and_emergency_abort(self):
        w = self.win
        self._switch_to_sim()
        self._create_sim_block(trials=2)
        wf = w.workflow
        assert wf is not None
        w._on_start_block()
        w._sim_tick()
        w._on_video_started()
        w._on_sync_start_done()
        w._on_ready()
        wf.min_hold_after_landing_s = 0.05
        w._on_mark_landing()
        w._refresh_ui()
        self.assertTrue(w.btn_pause.isEnabled())
        self.assertTrue(w.btn_abort.isEnabled())
        self.assertTrue(w.btn_emergency.isEnabled())

        w._on_pause_toggle()
        self.assertTrue(wf.paused)
        self.assertEqual(w.btn_pause.text(), "恢复流程")
        self.assertIn("已暂停", w.lbl_prompt.text())
        w._refresh_ui()
        self.assertFalse(w.btn_release.isEnabled())
        self.assertFalse(w.btn_landing.isEnabled())
        samples_before = wf.session.sample_count
        w._sim_tick()
        self.assertGreater(wf.session.sample_count, samples_before)  # 暂停期间 IMU 继续
        self.assertIn("流程已暂停", w.lbl_hint.text())

        w._on_pause_toggle()
        self.assertFalse(wf.paused)
        self.assertEqual(w.btn_pause.text(), "暂停流程")
        time.sleep(0.08)
        w._refresh_ui()
        self.assertTrue(w.btn_release.isEnabled())

        # 恢复后仍可紧急中止
        w._on_emergency()
        self.assertTrue(wf.ended)
        self.assertEqual(wf.metadata["status"], "emergency_aborted")
        self.assertIn("已紧急中止", w.lbl_prompt.text())
        with open(wf.block_dir / "trials.csv", encoding="utf-8", newline="") as fh:
            trials = list(csv.DictReader(fh))
        self.assertEqual(len(trials), 1)
        self.assertEqual(trials[0]["trial_state"], "interrupted")
        self.assertEqual(list(wf.video_dir.iterdir()), [])

    def test_gui_no_video_practice_toggle_and_flow(self):
        w = self.win
        self._switch_to_sim()
        # 正式实验强制录像；预实验/熟悉练习可取消
        w.collection_combo.setCurrentIndex(2)  # formal
        self.assertTrue(w.record_video_check.isChecked())
        self.assertFalse(w.record_video_check.isEnabled())
        w.collection_combo.setCurrentIndex(0)  # pilot
        self.assertTrue(w.record_video_check.isEnabled())
        w.record_video_check.setChecked(False)
        self._create_sim_block(trials=1)
        wf = w.workflow
        assert wf is not None
        self.assertFalse(wf.metadata["video_enabled"])
        self.assertIn("未录像", w.lbl_recording_order.text())
        self.assertIn("未录像", w.lbl_hint.text())
        wf.min_hold_after_landing_s = 0.05
        w._on_start_block()
        # 跳过录像/同步：直接进入第 1 次准备
        self.assertEqual(wf.state, STATE_TRIAL_READY)
        self.assertIn("第 1/1 次：请准备", w.lbl_prompt.text())
        w._refresh_ui()
        self.assertFalse(w.btn_video_started.isEnabled())
        self.assertTrue(w.btn_ready.isEnabled())
        w._sim_tick()
        w._on_ready()
        w._on_mark_landing()
        time.sleep(0.08)
        w._refresh_ui()
        w._on_release()
        w._on_trial_end()
        self.assertTrue(wf.ended)
        self.assertEqual(wf.metadata["status"], "completed")
        self.assertIn("本组采集完成", w.lbl_prompt.text())
        self.assertTrue(any("未录像" in m[1] for m in FakeMessageBox.messages))
        with open(wf.block_dir / "events.csv", encoding="utf-8", newline="") as fh:
            types = [r["event_type"] for r in csv.DictReader(fh)]
        for forbidden in (
            "video_start_cue",
            "video_start_confirmed",
            "video_stop_cue",
            "video_stop_confirmed",
            "sync_start_cue",
            "sync_end_cue",
        ):
            self.assertNotIn(forbidden, types)
        self.assertEqual(types[-1], "imu_recording_stop")
        with open(self.tmp_path / "data" / "simulation" / "recording_index.csv", encoding="utf-8", newline="") as fh:
            idx = list(csv.DictReader(fh))
        self.assertEqual(idx[0]["status"], "completed")
        self.assertEqual(idx[0]["video_start_confirmed"], "false")
        self.assertEqual(idx[0]["video_stop_confirmed"], "false")
        self.assertIn("未录像", idx[0]["note"])
        self.assertEqual(list(wf.video_dir.iterdir()), [])

    def test_device_selection_prefers_wt_and_does_not_preselect_unknown(self):
        w = self.win
        self.assertEqual(w.mode, "real")
        # 只扫到未知名称设备：不默认选中，并提示未发现 WT 设备
        w._on_devices_ready(
            [
                {
                    "name": "(未知名称)",
                    "address": "69:C1:2C:30:91:65",
                    "rssi": -54,
                    "is_wt_prefixed": False,
                }
            ]
        )
        self.assertIsNone(w.device_combo.currentData())
        self.assertIn("未发现 WT", w.lbl_conn_detail.text())
        FakeMessageBox.messages.clear()
        w._on_connect_clicked()
        self.assertFalse(w.ble_connecting)
        self.assertTrue(any("尚未选择设备" in m[1] for m in FakeMessageBox.messages))

        # 扫到 WT 设备：自动预选 WT 项
        w._on_devices_ready(
            [
                {
                    "name": "(未知名称)",
                    "address": "69:C1:2C:30:91:65",
                    "rssi": -50,
                    "is_wt_prefixed": False,
                },
                {
                    "name": "WT901BLE67",
                    "address": "DA:78:24:DA:D8:C9",
                    "rssi": -40,
                    "is_wt_prefixed": True,
                },
            ]
        )
        self.assertEqual(w.device_combo.currentData(), "DA:78:24:DA:D8:C9")
        self.assertIn("[WT]", w.device_combo.currentText())
        self.assertIn("优先显示 WT", w.lbl_conn_detail.text())

    def test_real_mode_connection_status_and_real_data_path(self):
        w = self.win
        self.assertEqual(w.mode, "real")
        # 未连接时的提示与按钮状态
        w._refresh_ui()
        self.assertIn("IMU 未连接", w.lbl_conn_header.text())
        self.assertEqual(w.btn_connect.text(), "连接 IMU")
        self.assertFalse(w.btn_scan.isEnabled() is False)
        # 点击创建组应因未连接 IMU 失败并给出提示
        w._on_create_block()
        self.assertIsNone(w.workflow)
        self.assertTrue(any("IMU 尚未连接" in m[2] or "无法创建新组" in m[1] for m in FakeMessageBox.messages))

        # 模拟 BLE 已连接状态（不访问真实蓝牙）：确认界面状态显示
        w.ble_connected = True
        w.ble_info = {
            "name": "WT901BLE67",
            "address": "AA:BB:CC:DD:EE:FF",
            "notify_uuid": "0000ffe4-0000-1000-8000-00805f9a34fb",
            "write_uuid": "0000ffe9-0000-1000-8000-00805f9a34fb",
            "configured_rate_hz": None,
            "rate_configuration": "unchanged_device_default",
        }
        w.lbl_conn_detail.setText("已连接测试设备")
        w._refresh_ui()
        self.assertIn("IMU 已连接：WT901BLE67", w.lbl_conn_header.text())
        self.assertEqual(w.btn_connect.text(), "断开 IMU")
        self.assertTrue(w.btn_connect.isEnabled())

        # 创建真实工作区组（临时 data 目录）并手动灌入通知冒烟保存
        w.collection_combo.setCurrentIndex(2)  # formal
        w.expected_trials_spin.setValue(1)
        FakeMessageBox.messages.clear()
        w._on_create_block()
        self.assertIsNotNone(w.workflow)
        wf = w.workflow
        assert wf is not None
        self.assertTrue(str(wf.block_dir).startswith(str(self.tmp_path / "data" / "formal")))
        w._on_start_block()
        # 模拟 BLE 通知由主线程直接送入
        data = b"".join(encode_motion_frame(az_g=1.0) for _ in range(4))
        for _ in range(3):
            w._handle_notification_bytes(data)
        self.assertEqual(wf.session.sample_count, 12)
        wf.min_hold_after_landing_s = 0.01
        w._on_video_started()
        w._on_sync_start_done()
        w._on_ready()
        w._on_mark_landing()
        time.sleep(0.03)
        w._refresh_ui()
        w._on_release()
        w._on_trial_end()
        w._on_sync_end_done()
        w._on_video_stopped()
        self.assertTrue(wf.ended)
        meta = json.loads((wf.block_dir / "metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["data_source"], "real_device")
        self.assertFalse(meta["is_simulation"])
        self.assertEqual(meta["imu"]["device"]["name"], "WT901BLE67")
        self.assertEqual(list(wf.video_dir.iterdir()), [])
        quality = json.loads((wf.imu_dir / "quality_log.json").read_text(encoding="utf-8"))
        self.assertEqual(quality["mode"], "real_ble")
        self.assertEqual(quality["data_source"], "real_device")

        # 手动断开（已结束组，不应要求中止）
        w.ble_connected = False
        w.ble_info = None
        w._on_ble_disconnected("记录者手动断开 IMU", False)
        w._refresh_ui()
        self.assertIn("IMU 未连接", w.lbl_conn_header.text())
        self.assertEqual(w.btn_connect.text(), "连接 IMU")


if __name__ == "__main__":
    unittest.main()
