"""阶段 2 工作台核心测试：被试/条件校验、组流程状态机、事件/试次、恢复与模拟隔离。"""

from __future__ import annotations

import csv
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from balance_collector.clock import VirtualClock  # noqa: E402
from balance_collector.models import (  # noqa: E402
    BlockRequest,
    PlanConfig,
    ValidationError,
    compute_condition,
    normalize_outcomes,
    normalize_subject,
    normalize_video_settings,
)
from balance_collector.simulation_runner import (  # noqa: E402
    SimulatedDevice,
    run_demo_simulation,
    run_full_block,
)
from balance_collector.workflow import (  # noqa: E402
    STATE_AWAITING_SYNC_END,
    STATE_AWAITING_SYNC_START,
    STATE_AWAITING_VIDEO_START,
    STATE_AWAITING_VIDEO_STOP,
    STATE_COMPLETED,
    STATE_CREATED,
    STATE_EMERGENCY_ABORTED,
    STATE_ABORTED,
    STATE_TRIAL_JUMPING,
    STATE_TRIAL_READY,
    STATE_TRIAL_RELEASE_PROMPTED,
    STATE_TRIAL_REST,
    BlockWorkflow,
    Workbench,
    WorkflowError,
)
from balance_collector.workspace import INDEX_COLUMNS, Workspace  # noqa: E402

S01 = {
    "subject_id": "S01",
    "height_cm": 175.0,
    "left_leg_cm": 85.0,
    "right_leg_cm": 86.0,
    "dominant_leg": "right",
    "footwear": "运动鞋",
    "notes": "测试",
}
S02 = {
    "subject_id": "S02",
    "height_cm": 168.0,
    "left_leg_cm": 80.0,
    "right_leg_cm": 81.0,
    "dominant_leg": "unknown",
    "footwear": "",
    "notes": "",
}


def read_csv_rows(path: Path) -> list[dict[str, str]]:
    with open(path, "r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def read_csv_header(path: Path) -> list[str]:
    with open(path, "r", encoding="utf-8", newline="") as fh:
        return next(csv.reader(fh))


class WorkflowTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.clock = VirtualClock(
            start_monotonic_ns=1_000_000_000,
            start_utc=datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc),
        )
        self.sim_root = self.tmp_path / "simulation"
        self.workspace = Workspace(self.sim_root, data_source="simulated")
        self.wb = Workbench(self.workspace, self.clock)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def make_block(
        self,
        subject=S01,
        *,
        collection_type="formal",
        support_leg="L",
        distance_ratio=0.5,
        expected_trials=5,
        actual_set_distance_cm=None,
        video_settings=None,
        imu_settings=None,
        note="",
    ) -> BlockWorkflow:
        return self.wb.create_block(
            subject,
            BlockRequest(
                subject_id=subject["subject_id"],
                collection_type=collection_type,
                support_leg=support_leg,
                distance_ratio=distance_ratio,
                expected_trials=expected_trials,
                actual_set_distance_cm=actual_set_distance_cm,
                note=note,
                video_settings=video_settings
                if video_settings is not None
                else {"device": "测试手机", "resolution": "1920x1080", "nominal_fps": 60},
                imu_settings=imu_settings
                if imu_settings is not None
                else {
                    "configured_rate_hz": 100,
                    "rate_configuration": "command_sent",
                    "wear_orientation_note": "后腰正中",
                },
            ),
        )

    def start_block(self, wf: BlockWorkflow) -> SimulatedDevice:
        wf.start()
        dev = SimulatedDevice(wf, self.clock)
        dev.advance(1.0)
        return dev

    def complete_one_trial(
        self,
        wf: BlockWorkflow,
        dev: SimulatedDevice,
        outcomes,
        *,
        note="",
        mark_landing=True,
        hold_s=5.2,
    ):
        dev.advance(2.0)
        wf.confirm_ready()
        dev.advance(1.2)
        if mark_landing:
            wf.mark_landing("测试记录者粗略标记")
        dev.advance(hold_s)
        wf.release_trial()
        dev.advance(0.5)
        return wf.record_trial_outcome(outcomes, note=note)


class TestModelsAndValidation(unittest.TestCase):
    def test_subject_validation(self):
        info = normalize_subject(S01)
        self.assertEqual(info["subject_id"], "S01")
        self.assertEqual(info["left_leg_cm"], 85.0)
        self.assertEqual(info["dominant_leg"], "right")
        for bad_id in ["", "S/01", "../S01", "含中文", "a" * 33]:
            with self.assertRaises(ValidationError):
                normalize_subject({**S01, "subject_id": bad_id})
        with self.assertRaises(ValidationError):
            normalize_subject({**S01, "height_cm": 50})
        with self.assertRaises(ValidationError):
            normalize_subject({**S01, "left_leg_cm": 200})
        with self.assertRaises(ValidationError):
            normalize_subject({**S01, "left_leg_cm": 180, "height_cm": 170})
        with self.assertRaises(ValidationError):
            normalize_subject({**S01, "height_cm": "abc"})
        with self.assertRaises(ValidationError):
            normalize_subject({**S01, "dominant_leg": "both"})
        blank_dom = normalize_subject({**S01, "dominant_leg": ""})
        self.assertEqual(blank_dom["dominant_leg"], "unknown")

    def test_distance_calculation_and_manual_actual_distance(self):
        info = normalize_subject(S01)
        for ratio, expected_left, expected_right in [
            (0.5, 42.5, 43.0),
            (0.75, 63.75, 64.5),
            (1.0, 85.0, 86.0),
        ]:
            req_l = BlockRequest("S01", "formal", "L", ratio).normalized()
            cond_l = compute_condition(info, req_l)
            self.assertAlmostEqual(cond_l["calculated_target_distance_cm"], expected_left)
            self.assertAlmostEqual(cond_l["target_distance_cm"], expected_left)
            self.assertIsNone(cond_l["actual_set_distance_cm"])
            self.assertEqual(cond_l["target_distance_source"], "calculated")
            req_r = BlockRequest("S01", "formal", "R", ratio).normalized()
            cond_r = compute_condition(info, req_r)
            self.assertAlmostEqual(cond_r["calculated_target_distance_cm"], expected_right)

        req_manual = BlockRequest(
            "S01", "formal", "L", 0.5, actual_set_distance_cm=40.0
        ).normalized()
        cond = compute_condition(info, req_manual)
        self.assertEqual(cond["calculated_target_distance_cm"], 42.5)
        self.assertEqual(cond["actual_set_distance_cm"], 40.0)
        self.assertEqual(cond["target_distance_cm"], 40.0)
        self.assertEqual(cond["target_distance_source"], "manual_input")

        with self.assertRaises(ValidationError):
            BlockRequest("S01", "formal", "L", 0.6).normalized()
        with self.assertRaises(ValidationError):
            BlockRequest("S01", "formal", "X", 0.5).normalized()
        with self.assertRaises(ValidationError):
            BlockRequest("S01", "badtype", "L", 0.5).normalized()
        with self.assertRaises(ValidationError):
            BlockRequest("S01", "formal", "L", 0.5, expected_trials=0).normalized()
        with self.assertRaises(ValidationError):
            BlockRequest("S01", "formal", "L", 0.5, actual_set_distance_cm=-5).normalized()

    def test_video_and_outcome_normalization(self):
        empty = normalize_video_settings(None)
        self.assertEqual(empty["source"], "not_provided")
        self.assertIsNone(empty["device"])
        manual = normalize_video_settings({"device": "手机", "resolution": "1080p", "nominal_fps": 60})
        self.assertEqual(manual["source"], "manual_input")
        self.assertEqual(manual["nominal_fps"], 60.0)
        with self.assertRaises(ValidationError):
            normalize_video_settings({"nominal_fps": -1})

        self.assertEqual(normalize_outcomes(None), "")
        self.assertEqual(normalize_outcomes([]), "")
        self.assertEqual(normalize_outcomes(["off_target", "compensatory_step"]), "off_target;compensatory_step")
        self.assertEqual(normalize_outcomes("off_target;compensatory_step;off_target"), "off_target;compensatory_step")
        self.assertEqual(normalize_outcomes("unknown"), "unknown")
        with self.assertRaises(ValidationError):
            normalize_outcomes(["not_a_code"])

    def test_default_plan_config(self):
        plan = PlanConfig()
        self.assertEqual(plan.planned_blocks_per_subject(), 12)
        self.assertEqual(plan.planned_trials_per_subject(), 60)
        self.assertEqual(plan.planned_blocks_total(), 48)
        self.assertEqual(plan.planned_trials_total(), 240)
        order = plan.suggested_order(0)
        self.assertEqual(len(order), 12)
        self.assertEqual(sum(1 for c in order if c["support_leg"] == "L" and c["distance_ratio"] == 0.5), 2)


class TestBlockCreationAndStorage(WorkflowTestBase):
    def test_create_block_structure_and_initial_files(self):
        wf = self.make_block(S01, note="初始备注")
        self.assertEqual(wf.block_id, "S01_B01")
        self.assertEqual(wf.recording_order, 1)
        self.assertEqual(wf.state, STATE_CREATED)
        block_dir = wf.block_dir
        self.assertEqual(block_dir.parent, self.sim_root / "formal" / "S01")
        self.assertTrue((block_dir / "imu").is_dir())
        self.assertTrue((block_dir / "video").is_dir())
        self.assertEqual(list((block_dir / "video").iterdir()), [])
        self.assertEqual((block_dir / "imu").exists(), True)
        for name in ("metadata.json", "events.csv", "trials.csv", "video_manifest.json"):
            self.assertTrue((block_dir / name).is_file(), name)
        self.assertTrue((block_dir.parent / "subject.json").is_file())

        # events/trials 表头与类型
        self.assertIn("event_type", read_csv_header(block_dir / "events.csv"))
        self.assertIn("outcomes", read_csv_header(block_dir / "trials.csv"))

        # 全局拍摄顺序清单
        index_path = self.sim_root / "recording_index.csv"
        header = read_csv_header(index_path)
        for col in INDEX_COLUMNS[:12]:
            self.assertIn(col, header)
        rows = read_csv_rows(index_path)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["recording_order"], "1")
        self.assertEqual(row["block_id"], "S01_B01")
        self.assertEqual(row["subject_id"], "S01")
        self.assertEqual(row["collection_type"], "formal")
        self.assertEqual(row["support_leg"], "L")
        self.assertEqual(row["distance_ratio"], "0.5")
        self.assertEqual(row["target_distance_cm"], "42.5")
        self.assertEqual(row["video_dir"], "formal/S01/S01_B01/video")
        self.assertEqual(row["video_start_confirmed"], "false")
        self.assertEqual(row["video_stop_confirmed"], "false")
        self.assertEqual(row["status"], "created")
        self.assertEqual(row["data_source"], "simulated")

        # metadata 内容
        meta = json.loads((block_dir / "metadata.json").read_text(encoding="utf-8"))
        required = [
            "schema_version",
            "subject_id",
            "block_id",
            "actual_condition_order",
            "leg_length_cm",
            "distance_ratio",
            "calculated_target_distance_cm",
            "actual_set_distance_cm",
            "target_distance_cm",
            "expected_trials",
            "completed_trials",
            "imu",
            "collection_type",
            "software_version",
            "status",
            "notes",
        ]
        for key in required:
            self.assertIn(key, meta, key)
        self.assertEqual(meta["data_source"], "simulated")
        self.assertTrue(meta["is_simulation"])
        self.assertEqual(meta["leg_length_cm"], 85.0)
        self.assertEqual(meta["calculated_target_distance_cm"], 42.5)
        self.assertIsNone(meta["actual_set_distance_cm"])
        self.assertEqual(meta["target_distance_cm"], 42.5)
        self.assertEqual(meta["expected_trials"], 5)
        self.assertEqual(meta["completed_trials"], 0)
        self.assertEqual(meta["collection_type"], "formal")
        self.assertEqual(meta["imu"]["configured_rate_hz"], 100)
        self.assertEqual(meta["imu"]["wear_orientation_note"], "后腰正中")
        self.assertEqual(meta["video_settings"]["nominal_fps"], 60.0)
        self.assertEqual(meta["video_settings"]["source"], "manual_input")
        self.assertEqual(meta["subject_snapshot"]["left_leg_cm"], 85.0)
        self.assertEqual(len(meta["actual_condition_order"]), 1)
        self.assertEqual(meta["actual_condition_order"][0]["block_id"], "S01_B01")

        # video_manifest：在组根目录，不在 video/ 内，不记录虚构视频文件名
        manifest = json.loads((block_dir / "video_manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["block_id"], "S01_B01")
        self.assertEqual(manifest["recording_order"], 1)
        self.assertEqual(manifest["video_dir"], "video")
        self.assertFalse(manifest["video_start_confirmed"])
        self.assertFalse(manifest["video_stop_confirmed"])
        for key in (
            "video_start_cue",
            "video_start_confirmed",
            "video_stop_cue",
            "video_stop_confirmed",
            "sync_start_cue",
            "sync_start_confirmed",
            "sync_end_cue",
            "sync_end_confirmed",
        ):
            self.assertIn(key, manifest["event_links"])
            self.assertIsNone(manifest["event_links"][key])
        manifest_text = json.dumps(manifest, ensure_ascii=False)
        self.assertNotIn(".mp4", manifest_text)
        self.assertNotIn("imported", manifest_text.lower())

        subject_json = json.loads((block_dir.parent / "subject.json").read_text(encoding="utf-8"))
        self.assertEqual(subject_json["data_source"], "simulated")
        self.assertTrue(subject_json["is_simulation"])
        self.assertEqual(subject_json["left_leg_cm"], 85.0)
        wf.close()

    def test_unique_block_ids_recording_order_and_anti_overwrite(self):
        wf1 = self.make_block(S01)
        wf2 = self.make_block(S01, support_leg="R")
        wf3 = self.make_block(S02, collection_type="pilot")
        self.assertEqual([wf1.block_id, wf2.block_id, wf3.block_id], ["S01_B01", "S01_B02", "S02_B01"])
        self.assertEqual([wf1.recording_order, wf2.recording_order, wf3.recording_order], [1, 2, 3])
        self.assertTrue(wf3.block_dir.is_dir())
        self.assertEqual(
            wf3.block_dir.relative_to(self.sim_root).as_posix(), "pilot/S02/S02_B01"
        )
        # 预置一个已存在的目录，分配组号时必须跳过，不能覆盖
        existing_dir = self.sim_root / "formal" / "S01" / "S01_B03"
        existing_dir.mkdir(parents=True)
        marker = existing_dir / "keep.txt"
        marker.write_text("do not overwrite", encoding="utf-8")
        wf4 = self.make_block(S01)
        self.assertEqual(wf4.block_id, "S01_B04")
        self.assertEqual(wf4.recording_order, 4)
        self.assertFalse((wf4.block_dir / "keep.txt").exists())
        self.assertEqual(marker.read_text(encoding="utf-8"), "do not overwrite")
        wf4.close()
        for wf in (wf1, wf2, wf3):
            wf.close()

    def test_abort_created_block_marks_video_not_started(self):
        wf = self.make_block(S01)
        summary = wf.abort("尚未开始录像即取消", emergency=False)
        self.assertEqual(summary["status"], "aborted")
        meta = json.loads((wf.block_dir / "metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["status"], "aborted")
        self.assertFalse(meta["video_start_confirmed"])
        self.assertFalse(meta["video_stop_confirmed"])
        self.assertEqual(meta["abort_type"], "normal")
        self.assertEqual(meta["abort_reason"], "尚未开始录像即取消")
        rows = read_csv_rows(self.sim_root / "recording_index.csv")
        self.assertEqual(rows[0]["status"], "aborted")
        self.assertEqual(rows[0]["video_start_confirmed"], "false")
        self.assertIn("中止", rows[0]["note"])
        self.assertEqual(list((wf.block_dir / "video").iterdir()), [])
        events = read_csv_rows(wf.block_dir / "events.csv")
        self.assertEqual([e["event_type"] for e in events], ["abort"])
        self.assertFalse((wf.block_dir / "imu" / "imu_raw.csv").exists())


class TestFullFlow(WorkflowTestBase):
    def test_full_five_trial_flow_and_outputs(self):
        wf = self.make_block(S01, note="完整流程")
        start_info = wf.start()
        self.assertEqual(wf.state, STATE_AWAITING_VIDEO_START)
        self.assertEqual(start_info["prompt"], "请开始录制视频")
        dev = SimulatedDevice(wf, self.clock)

        # 状态限制：视频未确认前不能继续
        with self.assertRaises(WorkflowError):
            wf.confirm_sync_start()
        with self.assertRaises(WorkflowError):
            wf.record_trial_outcome(["normal_complete"])
        dev.advance(1.5)
        self.assertGreater(wf.session.sample_count, 0)

        wf.confirm_video_start()
        self.assertEqual(wf.state, STATE_AWAITING_SYNC_START)
        with self.assertRaises(WorkflowError):
            wf.confirm_video_start()  # 重复点击
        dev.advance(1.0)
        wf.confirm_sync_start()
        self.assertEqual(wf.state, STATE_TRIAL_READY)
        self.assertEqual(wf.current_trial_index, 1)
        self.assertEqual(wf.trial_id, "S01_B01_T01")
        with self.assertRaises(WorkflowError):
            wf.record_trial_outcome(["normal_complete"])  # 尚未发跳跃提示
        dev.advance(2.0)
        wf.confirm_ready()
        self.assertEqual(wf.state, STATE_TRIAL_JUMPING)
        with self.assertRaises(WorkflowError):
            wf.confirm_ready()  # 重复点击

        dev.advance(1.2)
        wf.mark_landing("第一次落地")
        with self.assertRaises(WorkflowError):
            wf.mark_landing("重复")  # 重复点击
        st = wf.release_status()
        self.assertFalse(st["allowed"])
        with self.assertRaises(WorkflowError):
            wf.release_trial()  # 距离标记落地不足 5 秒
        dev.advance(4.8)
        self.assertFalse(wf.release_status()["allowed"])
        with self.assertRaises(WorkflowError):
            wf.release_trial()
        dev.advance(0.3)
        self.assertTrue(wf.release_status()["allowed"])
        wf.release_trial()
        self.assertEqual(wf.state, STATE_TRIAL_RELEASE_PROMPTED)
        with self.assertRaises(WorkflowError):
            wf.release_trial()  # 重复点击
        dev.advance(0.5)
        result1 = wf.record_trial_outcome(
            ["off_target", "compensatory_step"], note="偏离且补偿落脚"
        )
        self.assertEqual(wf.state, STATE_TRIAL_REST)
        self.assertEqual(wf.completed_trials, 1)
        self.assertIn("rest_start", result1)
        self.assertIn("prompt", result1)
        self.assertFalse(wf.rest_status()["allowed"])
        with self.assertRaises(WorkflowError):
            wf.confirm_next_trial()  # 休息未满
        dev.advance(10.1)
        self.assertTrue(wf.rest_status()["allowed"])
        wf.confirm_next_trial()
        self.assertEqual(wf.state, STATE_TRIAL_READY)
        self.assertEqual(wf.current_trial_index, 2)

        # 试次 2：正常完成
        self.complete_one_trial(wf, dev, ["normal_complete"], note="第2次正常")
        self.assertEqual(wf.state, STATE_TRIAL_REST)
        dev.advance(10.1)
        wf.confirm_next_trial()

        # 试次 3：未知
        self.complete_one_trial(wf, dev, "unknown", note="未知")
        dev.advance(10.1)
        wf.confirm_next_trial()

        # 试次 4：不记录落地标记（可选）；未填写结果也保留空白
        dev.advance(2.0)
        wf.confirm_ready()
        dev.advance(1.2)
        status_unmarked = wf.release_status()
        self.assertTrue(status_unmarked["allowed"])
        self.assertFalse(status_unmarked["landing_marked"])
        dev.advance(5.2)
        wf.release_trial(note="未标记落地")
        dev.advance(0.5)
        wf.record_trial_outcome([], note="")
        dev.advance(10.1)
        wf.confirm_next_trial()

        # 试次 5：最后一试次后不再 rest_start，而是 sync_end_cue
        dev.advance(2.0)
        wf.confirm_ready()
        dev.advance(1.2)
        wf.mark_landing("最后一次")
        dev.advance(5.2)
        wf.release_trial()
        dev.advance(0.5)
        result5 = wf.record_trial_outcome(["normal_complete"], note="第5次正常")
        self.assertEqual(wf.state, STATE_AWAITING_SYNC_END)
        self.assertIn("sync_end_cue", result5)
        self.assertNotIn("rest_start", result5)
        self.assertEqual(wf.completed_trials, 5)

        dev.advance(1.0)
        wf.confirm_sync_end()
        self.assertEqual(wf.state, STATE_AWAITING_VIDEO_STOP)
        with self.assertRaises(WorkflowError):
            wf.confirm_sync_end()  # 重复点击
        dev.advance(1.0)
        summary = wf.confirm_video_stopped()
        self.assertEqual(wf.state, STATE_COMPLETED)
        self.assertTrue(wf.ended)
        self.assertEqual(summary["status"], "completed")
        self.assertEqual(summary["completed_trials"], 5)
        with self.assertRaises(WorkflowError):
            wf.confirm_video_stopped()
        with self.assertRaises(WorkflowError):
            wf.pause()

        # ---- 事件序列 ----
        events = read_csv_rows(wf.block_dir / "events.csv")
        event_types = [e["event_type"] for e in events]
        expected_prefix = [
            "imu_recording_start",
            "video_start_cue",
            "video_start_confirmed",
            "sync_start_cue",
            "sync_start_confirmed",
            "ready_cue",
            "jump_cue",
            "landing_operator_mark",
            "release_cue",
            "trial_end",
            "rest_start",
        ]
        self.assertEqual(event_types[: len(expected_prefix)], expected_prefix)
        self.assertEqual(event_types[-5:], ["sync_end_cue", "sync_end_confirmed", "video_stop_cue", "video_stop_confirmed", "imu_recording_stop"])
        self.assertEqual(event_types.count("ready_cue"), 5)
        self.assertEqual(event_types.count("jump_cue"), 5)
        self.assertEqual(event_types.count("landing_operator_mark"), 4)
        self.assertEqual(event_types.count("release_cue"), 5)
        self.assertEqual(event_types.count("trial_end"), 5)
        self.assertEqual(event_types.count("rest_start"), 4)
        event_ids = [e["event_id"] for e in events]
        self.assertEqual(len(event_ids), len(set(event_ids)))
        # elapsed_s 单调不减，且与单调时钟一致
        elapsed = [float(e["elapsed_s"]) for e in events]
        self.assertEqual(elapsed, sorted(elapsed))
        self.assertAlmostEqual(elapsed[0], 0.0, places=6)
        # event_class 区分提示/操作者
        by_type = {}
        for e in events:
            by_type.setdefault(e["event_type"], set()).add(e["event_class"])
        self.assertEqual(by_type["video_start_cue"], {"cue"})
        self.assertEqual(by_type["video_start_confirmed"], {"operator"})
        self.assertEqual(by_type["landing_operator_mark"], {"operator_mark"})
        self.assertEqual(by_type["imu_recording_start"], {"system"})
        self.assertEqual(by_type["rest_start"], {"flow"})
        # 事件时间基准与同组 IMU 起始一致
        start_event = events[0]
        quality = json.loads((wf.block_dir / "imu" / "quality_log.json").read_text(encoding="utf-8"))
        self.assertEqual(int(start_event["monotonic_ns"]), quality["start"]["monotonic_ns"])

        # ---- trials.csv ----
        trials = read_csv_rows(wf.block_dir / "trials.csv")
        self.assertEqual(len(trials), 5)
        self.assertEqual([t["trial_id"] for t in trials], [f"S01_B01_T{i:02d}" for i in range(1, 6)])
        self.assertEqual([t["trial_index"] for t in trials], ["1", "2", "3", "4", "5"])
        self.assertEqual([t["outcomes"] for t in trials], [
            "off_target;compensatory_step",
            "normal_complete",
            "unknown",
            "",
            "normal_complete",
        ])
        self.assertEqual(trials[0]["operator_note"], "偏离且补偿落脚")
        self.assertEqual(trials[3]["operator_note"], "")
        self.assertEqual(trials[0]["landing_mark_event_id"], "E0008")
        self.assertEqual(trials[3]["landing_mark_event_id"], "")
        self.assertEqual(trials[3]["landing_mark_monotonic_ns"], "")
        for t in trials:
            self.assertEqual(t["trial_state"], "completed")
            self.assertIn(t["ready_cue_event_id"], event_ids)
            self.assertIn(t["jump_cue_event_id"], event_ids)
            self.assertIn(t["release_cue_event_id"], event_ids)
            self.assertIn(t["trial_end_event_id"], event_ids)
            self.assertEqual(t["support_leg"], "L")
            self.assertEqual(float(t["target_distance_cm"]), 42.5)

        # ---- video_manifest.json ----
        manifest = json.loads((wf.block_dir / "video_manifest.json").read_text(encoding="utf-8"))
        self.assertTrue(manifest["video_start_confirmed"])
        self.assertTrue(manifest["video_stop_confirmed"])
        links = manifest["event_links"]
        for key in (
            "video_start_cue",
            "video_start_confirmed",
            "sync_start_cue",
            "sync_start_confirmed",
            "sync_end_cue",
            "sync_end_confirmed",
            "video_stop_cue",
            "video_stop_confirmed",
        ):
            self.assertIsNotNone(links[key], key)
            self.assertIn(links[key]["event_id"], event_ids)
        self.assertEqual(links["video_start_cue"]["event_id"], "E0002")
        self.assertEqual(links["video_start_confirmed"]["event_id"], "E0003")

        # ---- metadata & recording_index ----
        meta = json.loads((wf.block_dir / "metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["status"], "completed")
        self.assertEqual(meta["completed_trials"], 5)
        self.assertTrue(meta["video_start_confirmed"])
        self.assertTrue(meta["video_stop_confirmed"])
        self.assertIsNotNone(meta["imu"]["measured"])
        self.assertGreater(meta["imu"]["measured"]["valid_samples"], 0)
        self.assertAlmostEqual(
            meta["imu"]["measured"]["average_valid_sample_rate_hz"], 100.0, delta=1.0
        )
        self.assertEqual(meta["imu"]["measured"]["parse_anomalies"], 0)
        self.assertEqual(len(meta["actual_condition_order"]), 1)
        self.assertEqual(meta["actual_condition_order"][0]["status"], "completed")

        index_rows = read_csv_rows(self.sim_root / "recording_index.csv")
        idx = index_rows[0]
        self.assertEqual(idx["status"], "completed")
        self.assertEqual(idx["video_start_confirmed"], "true")
        self.assertEqual(idx["video_stop_confirmed"], "true")
        self.assertEqual(idx["completed_trials"], "5")

        # ---- video/ 仍为空目录，且无任何视频文件 ----
        self.assertEqual(list((wf.block_dir / "video").iterdir()), [])

        # ---- IMU 文件与质量日志（明确标为模拟） ----
        raw_rows = read_csv_rows(wf.block_dir / "imu" / "imu_raw.csv")
        notif_rows = read_csv_rows(wf.block_dir / "imu" / "imu_notifications.csv")
        self.assertEqual(len(raw_rows), quality["counts"]["valid_samples"])
        self.assertEqual(len(raw_rows), quality["counts"]["sample_rows_written"])
        self.assertEqual(len(notif_rows), quality["counts"]["notifications"])
        self.assertEqual([int(r["sample_id"]) for r in raw_rows], list(range(1, len(raw_rows) + 1)))
        self.assertEqual([int(n["notification_id"]) for n in notif_rows], list(range(1, len(notif_rows) + 1)))
        self.assertEqual(set(r["frame_index_in_notification"] for r in raw_rows), {"0", "1", "2", "3"})
        self.assertEqual(quality["mode"], "simulated")
        self.assertEqual(quality["data_source"], "simulated")
        self.assertEqual(quality["status"], "completed")
        self.assertTrue(quality["is_final"])
        self.assertEqual(quality["tool"], "BalanceCollector workbench")
        self.assertEqual(quality["end"]["monotonic_ns"], int(events[-1]["monotonic_ns"]))
        self.assertGreater(quality["measured"]["average_valid_sample_rate_hz"], 0)

    def test_single_trial_short_block(self):
        wf = self.make_block(
            S01,
            support_leg="L",
            distance_ratio=1.0,
            expected_trials=1,
            actual_set_distance_cm=85.5,
            note="单次短片段",
        )
        summary = run_full_block(
            wf, self.clock, outcomes=[["normal_complete"]], trial_notes=["单次完成"]
        )
        self.assertEqual(summary["status"], "completed")
        self.assertEqual(summary["expected_trials"], 1)
        self.assertEqual(summary["completed_trials"], 1)
        events = read_csv_rows(wf.block_dir / "events.csv")
        types = [e["event_type"] for e in events]
        self.assertNotIn("rest_start", types)
        self.assertEqual(types.count("ready_cue"), 1)
        self.assertEqual(types.count("trial_end"), 1)
        trials = read_csv_rows(wf.block_dir / "trials.csv")
        self.assertEqual(len(trials), 1)
        meta = json.loads((wf.block_dir / "metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["calculated_target_distance_cm"], 85.0)
        self.assertEqual(meta["actual_set_distance_cm"], 85.5)
        self.assertEqual(meta["target_distance_cm"], 85.5)
        self.assertEqual(meta["target_distance_source"], "manual_input")
        self.assertEqual(list((wf.block_dir / "video").iterdir()), [])

    def test_next_block_without_video_file(self):
        wf1 = self.make_block(S01, expected_trials=1)
        run_full_block(wf1, self.clock, outcomes=[["normal_complete"]])
        self.assertEqual(list((wf1.block_dir / "video").iterdir()), [])
        wf2 = self.make_block(S01, expected_trials=1, support_leg="R")
        self.assertEqual(wf2.block_id, "S01_B02")
        self.assertEqual(wf2.recording_order, 2)
        self.assertEqual(wf2.state, STATE_CREATED)
        self.assertTrue((wf2.block_dir / "video").is_dir())
        wf2.close()


class TestPauseAndAbort(WorkflowTestBase):
    def test_pause_keeps_imu_recording_and_blocks_actions(self):
        wf = self.make_block(S01, expected_trials=1)
        dev = self.start_block(wf)
        dev.advance(1.0)
        wf.confirm_video_start()
        dev.advance(1.0)
        wf.confirm_sync_start()
        dev.advance(2.0)
        wf.confirm_ready()
        dev.advance(1.2)
        wf.mark_landing("落地")
        paused = wf.pause("记录者暂停")
        self.assertTrue(wf.paused)
        self.assertEqual(paused["event"]["event_type"], "pause")
        samples_before_pause = wf.session.sample_count
        with self.assertRaises(WorkflowError):
            wf.release_trial()
        with self.assertRaises(WorkflowError):
            wf.pause()  # 重复暂停
        dev.advance(2.0)  # 暂停期间 IMU 仍继续保存
        samples_during_pause = wf.session.sample_count
        self.assertGreater(samples_during_pause, samples_before_pause)
        wf.resume("继续")
        self.assertFalse(wf.paused)
        with self.assertRaises(WorkflowError):
            wf.resume()  # 未暂停
        dev.advance(4.0)
        wf.release_trial()
        dev.advance(0.5)
        wf.record_trial_outcome(["normal_complete"])
        dev.advance(1.0)
        wf.confirm_sync_end()
        dev.advance(1.0)
        summary = wf.confirm_video_stopped()
        self.assertEqual(summary["status"], "completed")
        events = read_csv_rows(wf.block_dir / "events.csv")
        types = [e["event_type"] for e in events]
        self.assertIn("pause", types)
        self.assertIn("resume", types)
        self.assertLess(types.index("pause"), types.index("resume"))
        raw_rows = read_csv_rows(wf.block_dir / "imu" / "imu_raw.csv")
        # 暂停期间样本仍在保存（样本时间跨越 pause 与 resume 事件）
        pause_ns = int(next(e["monotonic_ns"] for e in events if e["event_type"] == "pause"))
        resume_ns = int(next(e["monotonic_ns"] for e in events if e["event_type"] == "resume"))
        sample_times = [int(r["receive_monotonic_ns"]) for r in raw_rows]
        self.assertTrue(any(pause_ns < t < resume_ns for t in sample_times))

    def test_emergency_abort_mid_trial_preserves_data(self):
        wf = self.make_block(S01, expected_trials=5)
        dev = self.start_block(wf)
        dev.advance(1.0)
        wf.confirm_video_start()
        dev.advance(1.0)
        wf.confirm_sync_start()
        dev.advance(2.0)
        wf.confirm_ready()
        dev.advance(1.2)
        wf.mark_landing("落地")
        dev.advance(1.0)
        samples_before = wf.session.sample_count
        summary = wf.abort("被试不适", emergency=True)
        self.assertEqual(summary["status"], "emergency_aborted")
        self.assertEqual(wf.state, STATE_EMERGENCY_ABORTED)
        self.assertTrue(wf.ended)
        meta = json.loads((wf.block_dir / "metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["status"], "emergency_aborted")
        self.assertEqual(meta["abort_type"], "emergency")
        self.assertEqual(meta["abort_reason"], "被试不适")
        self.assertTrue(meta["video_start_confirmed"])
        self.assertFalse(meta["video_stop_confirmed"])
        self.assertEqual(meta["completed_trials"], 0)

        events = read_csv_rows(wf.block_dir / "events.csv")
        types = [e["event_type"] for e in events]
        self.assertEqual(types[-2:], ["abort", "imu_recording_stop"])
        self.assertNotIn("sync_end_cue", types)
        self.assertNotIn("video_stop_confirmed", types)

        trials = read_csv_rows(wf.block_dir / "trials.csv")
        self.assertEqual(len(trials), 1)
        self.assertEqual(trials[0]["trial_index"], "1")
        self.assertEqual(trials[0]["trial_state"], "interrupted")
        self.assertEqual(trials[0]["outcomes"], "")
        self.assertIn("紧急中止", trials[0]["operator_note"])
        self.assertEqual(trials[0]["trial_end_event_id"], "")
        self.assertEqual(trials[0]["jump_cue_event_id"], "E0007")

        idx = read_csv_rows(self.sim_root / "recording_index.csv")[0]
        self.assertEqual(idx["status"], "emergency_aborted")
        self.assertEqual(idx["video_start_confirmed"], "true")
        self.assertEqual(idx["video_stop_confirmed"], "false")
        self.assertEqual(idx["completed_trials"], "0")
        self.assertIn("紧急中止", idx["note"])

        quality = json.loads((wf.block_dir / "imu" / "quality_log.json").read_text(encoding="utf-8"))
        self.assertEqual(quality["status"], "emergency_aborted")
        self.assertTrue(quality["is_final"])
        self.assertGreater(quality["counts"]["valid_samples"], 0)
        raw_rows = read_csv_rows(wf.block_dir / "imu" / "imu_raw.csv")
        self.assertEqual(len(raw_rows), quality["counts"]["valid_samples"])
        self.assertGreaterEqual(len(raw_rows), samples_before)
        self.assertEqual(list((wf.block_dir / "video").iterdir()), [])
        with self.assertRaises(WorkflowError):
            wf.abort("again")
        with self.assertRaises(WorkflowError):
            wf.confirm_ready()

    def test_normal_abort_during_rest_keeps_completed_trial(self):
        wf = self.make_block(S01, expected_trials=5)
        dev = self.start_block(wf)
        dev.advance(1.0)
        wf.confirm_video_start()
        dev.advance(1.0)
        wf.confirm_sync_start()
        self.complete_one_trial(wf, dev, ["normal_complete"], note="第1次")
        self.assertEqual(wf.state, STATE_TRIAL_REST)
        summary = wf.abort("时间不足，中止本组", emergency=False)
        self.assertEqual(summary["status"], "aborted")
        self.assertEqual(wf.state, STATE_ABORTED)
        trials = read_csv_rows(wf.block_dir / "trials.csv")
        self.assertEqual(len(trials), 1)
        self.assertEqual(trials[0]["trial_state"], "completed")
        meta = json.loads((wf.block_dir / "metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["status"], "aborted")
        self.assertEqual(meta["abort_type"], "normal")
        self.assertEqual(meta["completed_trials"], 1)
        idx = read_csv_rows(self.sim_root / "recording_index.csv")[0]
        self.assertEqual(idx["status"], "aborted")
        self.assertEqual(idx["completed_trials"], "1")
        self.assertIn("中止", idx["note"])

    def test_abort_before_video_confirmed_marks_not_started(self):
        wf = self.make_block(S01)
        dev = self.start_block(wf)
        dev.advance(0.5)
        summary = wf.abort("设备问题", emergency=False)
        self.assertEqual(summary["status"], "aborted")
        meta = json.loads((wf.block_dir / "metadata.json").read_text(encoding="utf-8"))
        self.assertFalse(meta["video_start_confirmed"])
        self.assertFalse(meta["video_stop_confirmed"])
        idx = read_csv_rows(self.sim_root / "recording_index.csv")[0]
        self.assertEqual(idx["status"], "aborted")
        self.assertEqual(idx["video_start_confirmed"], "false")
        events = read_csv_rows(wf.block_dir / "events.csv")
        types = [e["event_type"] for e in events]
        self.assertNotIn("video_start_confirmed", types)
        self.assertEqual(types[-2:], ["abort", "imu_recording_stop"])
        quality = json.loads((wf.block_dir / "imu" / "quality_log.json").read_text(encoding="utf-8"))
        self.assertEqual(quality["status"], "aborted")
        self.assertTrue(quality["is_final"])


class TestSimulationAndProgress(WorkflowTestBase):
    def test_demo_simulation_is_separate_and_marked(self):
        real_root = self.tmp_path / "data_real"
        sim_root = self.tmp_path / "data_sim"
        results = run_demo_simulation(sim_root)
        self.assertTrue(results["is_simulation"])
        self.assertEqual(results["mode"], "simulated")
        self.assertFalse(real_root.exists())
        self.assertEqual(len(results["blocks"]), 3)
        self.assertTrue(all(v["exists"] and v["is_empty"] for v in results["video_dirs"]))

        # 所有模拟元数据/质量日志/索引都明确标记为模拟
        index_rows = read_csv_rows(sim_root / "recording_index.csv")
        self.assertEqual(len(index_rows), 3)
        self.assertTrue(all(r["data_source"] == "simulated" for r in index_rows))
        for block in results["blocks"]:
            bdir = Path(block["block_dir"])
            meta = json.loads((bdir / "metadata.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["data_source"], "simulated")
            self.assertTrue(meta["is_simulation"])
            quality = json.loads((bdir / "imu" / "quality_log.json").read_text(encoding="utf-8"))
            self.assertEqual(quality["mode"], "simulated")
            self.assertEqual(quality["data_source"], "simulated")
            manifest = json.loads((bdir / "video_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["data_source"], "simulated")
            self.assertEqual(list((bdir / "video").iterdir()), [])
            self.assertTrue((bdir / "imu" / "imu_raw.csv").is_file())

        # 紧急中止组保留未完成状态
        aborted = results["blocks"][2]
        self.assertEqual(aborted["status"], "emergency_aborted")
        self.assertEqual(aborted["block_id"], "S02_B01")
        pilot_dir = sim_root / "pilot" / "S02" / "S02_B01"
        self.assertTrue(pilot_dir.is_dir())
        trials = read_csv_rows(pilot_dir / "trials.csv")
        self.assertEqual(len(trials), 1)
        self.assertEqual(trials[0]["trial_state"], "interrupted")

        # 正式进度默认计划 48 组 / 240 次；模拟完成 2 组 6 次
        formal = results["progress_formal"]
        self.assertEqual(formal["planned"]["blocks_total"], 48)
        self.assertEqual(formal["planned"]["trials_total"], 240)
        self.assertEqual(formal["completed"], {"blocks": 2, "trials": 6})
        self.assertEqual(formal["remaining"], {"blocks": 46, "trials": 234})
        self.assertEqual(list(formal["subjects"].keys()), ["S01", "S02", "S03", "S04"])
        s01_order = formal["subjects"]["S01"]["actual_condition_order"]
        self.assertEqual([x["block_id"] for x in s01_order], ["S01_B01", "S01_B02"])
        self.assertEqual([x["status"] for x in s01_order], ["completed", "completed"])
        by_cond = formal["subjects"]["S01"]["by_condition"]
        self.assertEqual(by_cond["L_50%"]["completed_blocks"], 1)
        self.assertEqual(by_cond["L_50%"]["remaining_blocks"], 1)
        self.assertEqual(by_cond["R_100%"]["completed_trials"], 1)

    def test_progress_after_partial_completion_and_restart(self):
        wf1 = self.make_block(S01, expected_trials=1)
        run_full_block(wf1, self.clock, outcomes=[["normal_complete"]])
        # “重新打开程序”：新 Workbench 实例读取同一索引
        wb2 = Workbench(self.workspace, self.clock)
        progress = wb2.progress("formal")
        self.assertEqual(progress["completed"], {"blocks": 1, "trials": 1})
        self.assertEqual(progress["remaining"], {"blocks": 47, "trials": 239})
        self.assertEqual(progress["subjects"]["S01"]["completed_blocks"], 1)
        self.assertEqual(progress["subjects"]["S01"]["remaining_blocks"], 11)
        self.assertEqual(progress["subjects"]["S01"]["remaining_trials"], 59)
        self.assertEqual(progress["subjects"]["S02"]["completed_blocks"], 0)
        # 下一组拍摄顺序继续，不重置
        wf2 = wb2.create_block(
            S01,
            BlockRequest("S01", "formal", "R", 0.75, expected_trials=1),
        )
        self.assertEqual(wf2.block_id, "S01_B02")
        self.assertEqual(wf2.recording_order, 2)
        wf2.close()


class TestSubjectSnapshotAndResume(WorkflowTestBase):
    def test_subject_update_does_not_change_history_blocks(self):
        wf1 = self.make_block(S01, support_leg="L", distance_ratio=0.5, expected_trials=1)
        meta_before = json.loads((wf1.block_dir / "metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(meta_before["leg_length_cm"], 85.0)
        self.assertEqual(meta_before["target_distance_cm"], 42.5)
        wf1.close()

        updated = self.wb.update_subject({**S01, "left_leg_cm": 90.0, "notes": "修改后"})
        self.assertEqual(updated["left_leg_cm"], 90.0)
        subject_json = json.loads(
            (self.sim_root / "formal" / "S01" / "subject.json").read_text(encoding="utf-8")
        )
        self.assertEqual(subject_json["left_leg_cm"], 90.0)
        self.assertEqual(subject_json["notes"], "修改后")

        meta_after = json.loads((wf1.block_dir / "metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(meta_after["leg_length_cm"], 85.0)
        self.assertEqual(meta_after["target_distance_cm"], 42.5)
        self.assertEqual(meta_after["subject_snapshot"]["left_leg_cm"], 85.0)

        wf2 = self.make_block({**S01, "left_leg_cm": 90.0, "notes": "修改后"}, support_leg="L", distance_ratio=0.5, expected_trials=1)
        self.assertEqual(wf2.block_id, "S01_B02")
        meta2 = json.loads((wf2.block_dir / "metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(meta2["leg_length_cm"], 90.0)
        self.assertEqual(meta2["target_distance_cm"], 45.0)
        self.assertEqual(meta2["subject_snapshot"]["left_leg_cm"], 90.0)
        wf2.close()

    def test_resume_in_progress_block_after_restart(self):
        # 先在中断前完成一部分流程并 flush 数据
        wf = self.make_block(S01, expected_trials=5, note="恢复测试")
        dev = self.start_block(wf)
        dev.advance(1.0)
        wf.confirm_video_start()
        dev.advance(1.0)
        wf.confirm_sync_start()
        self.complete_one_trial(wf, dev, ["normal_complete"], note="第1次")
        self.assertEqual(wf.state, STATE_TRIAL_REST)
        dev.advance(1.0)
        wf.flush_imu()
        # 模拟进程异常退出：只释放已 flush 的文件句柄，不写最终质量日志/不标记正常结束
        wf.session.store.close()
        wf.close()
        # 中断前已写入的数据
        assert wf.block_id == "S01_B01"
        raw_before = read_csv_rows(wf.block_dir / "imu" / "imu_raw.csv")
        notif_before = read_csv_rows(wf.block_dir / "imu" / "imu_notifications.csv")
        events_before = read_csv_rows(wf.block_dir / "events.csv")
        self.assertGreater(len(raw_before), 0)
        self.assertEqual(len(events_before[-1]["event_type"]), len(events_before[-1]["event_type"]))

        # 模拟新的程序进程：新的 Workbench 实例（同一虚拟时钟前进后）
        self.clock.advance(5.0)
        wb_restart = Workbench(Workspace(self.sim_root, data_source="simulated"), self.clock)
        resumed = wb_restart.open_block("S01_B01")
        self.assertIsInstance(resumed, BlockWorkflow)
        self.assertFalse(resumed.ended)
        self.assertEqual(resumed.state, STATE_TRIAL_REST)
        self.assertEqual(resumed.current_trial_index, 1)
        self.assertEqual(resumed.completed_trials, 1)
        self.assertIsNotNone(resumed.session)
        self.assertEqual(resumed.session.sample_count, len(raw_before))
        self.assertEqual(resumed.session.notification_count, len(notif_before))

        events_after_resume = read_csv_rows(resumed.block_dir / "events.csv")
        self.assertEqual(len(events_after_resume), len(events_before) + 1)
        self.assertEqual(events_after_resume[-1]["event_type"], "workflow_resumed")
        meta = json.loads((resumed.block_dir / "metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["workflow"]["resumed_count"], 1)
        self.assertGreaterEqual(len(meta["technical_anomalies"]), 1)
        self.assertIn("中断", meta["technical_anomalies"][0])
        self.assertEqual(meta["imu"]["interruption_count"], 1)
        quality_mid = json.loads(
            (resumed.block_dir / "imu" / "quality_log.json").read_text(encoding="utf-8")
        )
        self.assertEqual(len(quality_mid["interruptions"]), 1)
        idx_mid = read_csv_rows(self.sim_root / "recording_index.csv")[0]
        self.assertIn("中断恢复", idx_mid["note"])

        # 继续完成剩余 4 次试次（期间产生新的 IMU 通知）
        dev2 = SimulatedDevice(resumed, self.clock)
        dev2.advance(10.1)  # 补足休息时间
        resumed.confirm_next_trial()
        self.complete_one_trial(resumed, dev2, ["normal_complete"], note="恢复后第2次")
        for idx in (3, 4, 5):
            dev2.advance(10.1)
            resumed.confirm_next_trial()
            self.complete_one_trial(resumed, dev2, ["normal_complete"], note=f"恢复后第{idx}次")
        self.assertEqual(resumed.state, STATE_AWAITING_SYNC_END)
        dev2.advance(1.0)
        resumed.confirm_sync_end()
        dev2.advance(1.0)
        summary = resumed.confirm_video_stopped()
        self.assertEqual(summary["status"], "completed")
        self.assertEqual(summary["completed_trials"], 5)

        # 事件/试次连续且无重复 ID
        all_events = read_csv_rows(resumed.block_dir / "events.csv")
        ids = [e["event_id"] for e in all_events]
        self.assertEqual(len(ids), len(set(ids)))
        types = [e["event_type"] for e in all_events]
        self.assertEqual(types.count("imu_recording_start"), 1)
        self.assertEqual(types.count("imu_recording_stop"), 1)
        self.assertEqual(types.count("workflow_resumed"), 1)
        self.assertEqual(types.count("ready_cue"), 5)
        trials = read_csv_rows(resumed.block_dir / "trials.csv")
        self.assertEqual(len(trials), 5)
        self.assertEqual([t["trial_id"] for t in trials], [f"S01_B01_T{i:02d}" for i in range(1, 6)])

        # IMU 文件续写：sample_id / notification_id 连续不重复，保留中断标记
        raw_after = read_csv_rows(resumed.block_dir / "imu" / "imu_raw.csv")
        notif_after = read_csv_rows(resumed.block_dir / "imu" / "imu_notifications.csv")
        self.assertGreater(len(raw_after), len(raw_before))
        self.assertEqual([int(r["sample_id"]) for r in raw_after], list(range(1, len(raw_after) + 1)))
        self.assertEqual(
            [int(n["notification_id"]) for n in notif_after], list(range(1, len(notif_after) + 1))
        )
        self.assertEqual(raw_after[: len(raw_before)], raw_before)
        quality = json.loads(
            (resumed.block_dir / "imu" / "quality_log.json").read_text(encoding="utf-8")
        )
        self.assertEqual(quality["status"], "completed")
        self.assertTrue(quality["is_final"])
        self.assertEqual(quality["counts"]["valid_samples"], len(raw_after))
        self.assertEqual(quality["counts"]["notifications"], len(notif_after))
        self.assertEqual(len(quality["interruptions"]), 1)
        self.assertIsNotNone(quality["measured"]["max_notification_gap_s"])
        self.assertGreater(quality["measured"]["max_notification_gap_s"], 1.0)
        self.assertGreater(len(quality["measured"]["long_notification_gaps"]), 0)

        # 重启后的下一组拍摄顺序继续
        wf_next = wb_restart.create_block(
            S01, BlockRequest("S01", "formal", "L", 0.75, expected_trials=1)
        )
        self.assertEqual(wf_next.block_id, "S01_B02")
        self.assertEqual(wf_next.recording_order, 2)
        wf_next.close()

        # 已完成的组再次打开是只读结束状态，不会追加事件
        reopened_final = wb_restart.open_block("S01_B01")
        self.assertTrue(reopened_final.ended)
        self.assertEqual(len(read_csv_rows(resumed.block_dir / "events.csv")), len(all_events))
        reopened_final.close()


class TestNoVideoPracticeFlow(WorkflowTestBase):
    """熟悉练习/预实验可不录像：跳过视频与同步提示，明确标记未录像，正式实验必须录像。"""

    def test_formal_cannot_disable_video(self):
        with self.assertRaises(ValidationError):
            BlockRequest("S01", "formal", "L", 0.5, video_enabled=False).normalized()

    def test_pilot_no_video_full_flow(self):
        wf = self.wb.create_block(
            S01,
            BlockRequest(
                subject_id="S01",
                collection_type="pilot",
                support_leg="L",
                distance_ratio=0.5,
                expected_trials=2,
                video_enabled=False,
                note="熟悉练习不录像",
            ),
        )
        meta = json.loads((wf.block_dir / "metadata.json").read_text(encoding="utf-8"))
        self.assertFalse(meta["video_enabled"])
        self.assertIn("未录像", meta["operator_note"])
        manifest = json.loads((wf.block_dir / "video_manifest.json").read_text(encoding="utf-8"))
        self.assertFalse(manifest["video_enabled"])
        self.assertTrue(any("未录像" in n for n in manifest["notes"]))
        index_rows = read_csv_rows(self.sim_root / "recording_index.csv")
        self.assertIn("未录像", index_rows[0]["note"])

        wf.min_hold_after_landing_s = 0.05
        wf.min_rest_s = 0.05
        wf.start()
        self.assertEqual(wf.state, STATE_TRIAL_READY)
        dev = SimulatedDevice(wf, self.clock)
        dev.advance(1.0)
        # 试次 1
        wf.confirm_ready()
        dev.advance(0.2)
        wf.mark_landing("粗略")
        dev.advance(0.1)
        wf.release_trial()
        dev.advance(0.1)
        wf.record_trial_outcome(["normal_complete"])
        self.assertEqual(wf.state, STATE_TRIAL_REST)
        dev.advance(0.1)
        wf.confirm_next_trial()
        # 试次 2 完成后自动结束，不再要求录像/同步确认
        wf.confirm_ready()
        dev.advance(0.2)
        wf.mark_landing("粗略")
        dev.advance(0.1)
        wf.release_trial()
        dev.advance(0.1)
        result = wf.record_trial_outcome(["normal_complete"])
        self.assertTrue(wf.ended)
        self.assertEqual(wf.state, STATE_COMPLETED)
        self.assertTrue(result.get("completed_without_video"))
        self.assertEqual(result["summary"]["status"], "completed")

        events = read_csv_rows(wf.block_dir / "events.csv")
        types = [e["event_type"] for e in events]
        for forbidden in (
            "video_start_cue",
            "video_start_confirmed",
            "sync_start_cue",
            "sync_start_confirmed",
            "sync_end_cue",
            "sync_end_confirmed",
            "video_stop_cue",
            "video_stop_confirmed",
        ):
            self.assertNotIn(forbidden, types)
        self.assertEqual(types[0], "imu_recording_start")
        self.assertEqual(types[-1], "imu_recording_stop")
        self.assertEqual(types.count("ready_cue"), 2)
        trials = read_csv_rows(wf.block_dir / "trials.csv")
        self.assertEqual(len(trials), 2)
        self.assertTrue(all(t["trial_state"] == "completed" for t in trials))

        meta = json.loads((wf.block_dir / "metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["status"], "completed")
        self.assertFalse(meta["video_start_confirmed"])
        self.assertFalse(meta["video_stop_confirmed"])
        self.assertIsNotNone(meta["imu"]["measured"])
        self.assertEqual(list((wf.block_dir / "video").iterdir()), [])
        idx = read_csv_rows(self.sim_root / "recording_index.csv")
        self.assertEqual(idx[0]["status"], "completed")
        self.assertEqual(idx[0]["video_start_confirmed"], "false")
        self.assertEqual(idx[0]["video_stop_confirmed"], "false")
        self.assertIn("未录像", idx[0]["note"])
        quality = json.loads((wf.block_dir / "imu" / "quality_log.json").read_text(encoding="utf-8"))
        self.assertEqual(quality["status"], "completed")
        self.assertGreater(quality["counts"]["valid_samples"], 0)

    def test_familiar_no_video_single_trial(self):
        wf = self.wb.create_block(
            S01,
            BlockRequest("S01", "familiar", "R", 1.0, expected_trials=1, video_enabled=False),
        )
        wf.min_hold_after_landing_s = 0.01
        wf.start()
        self.assertEqual(wf.state, STATE_TRIAL_READY)
        wf.confirm_ready()
        wf.mark_landing("粗略")
        self.clock.advance(0.05)
        wf.release_trial()
        result = wf.record_trial_outcome(["unknown"])
        self.assertTrue(wf.ended)
        self.assertEqual(result["summary"]["status"], "completed")
        self.assertTrue(str(wf.block_dir).startswith(str(self.sim_root / "pilot" / "S01")))
        self.assertEqual(list((wf.block_dir / "video").iterdir()), [])


if __name__ == "__main__":
    unittest.main()
