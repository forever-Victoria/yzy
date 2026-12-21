"""模拟整组实验流程。"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from .clock import VirtualClock
from .models import BlockRequest
from .simulator import encode_motion_frame
from .workflow import BlockWorkflow, Workbench
from .workspace import Workspace


class SimulatedDevice:
    def __init__(
        self,
        workflow: BlockWorkflow,
        clock: VirtualClock,
        *,
        sample_rate_hz: int = 100,
        frames_per_notification: int = 4,
    ) -> None:
        self.workflow = workflow
        self.clock = clock
        self.sample_rate_hz = sample_rate_hz
        self.frames_per_notification = frames_per_notification
        self.notification_interval_ns = int(
            round(1e9 * frames_per_notification / sample_rate_hz)
        )
        self.sample_counter = 0

    def _next_notification_bytes(self) -> bytes:
        frames = []
        for _ in range(self.frames_per_notification):
            self.sample_counter += 1
            t = self.sample_counter / self.sample_rate_hz
            frames.append(
                encode_motion_frame(
                    ax_g=0.01 * math.sin(t * 2.0),
                    ay_g=0.01 * math.cos(t * 1.3),
                    az_g=1.0 + 0.002 * math.sin(t * 5.0),
                    wx_deg_s=0.5 * math.sin(t),
                    wy_deg_s=0.3 * math.cos(t),
                    wz_deg_s=0.2 * math.sin(t * 0.7),
                    roll_deg=1.0 * math.sin(t * 0.5),
                    pitch_deg=0.5 * math.cos(t * 0.4),
                    yaw_deg=0.2 * math.sin(t * 0.2),
                )
            )
        return b"".join(frames)

    def advance(self, seconds: float) -> None:
        end_ns = self.clock.monotonic_ns() + int(round(seconds * 1e9))
        while self.clock.monotonic_ns() + self.notification_interval_ns <= end_ns:
            self.clock.advance(self.notification_interval_ns / 1e9)
            if self.workflow.session is not None and not self.workflow.ended:
                self.workflow.on_imu_notification(self._next_notification_bytes())
        remainder_ns = end_ns - self.clock.monotonic_ns()
        if remainder_ns > 0:
            self.clock.advance(remainder_ns / 1e9)


def run_full_block(
    workflow: BlockWorkflow,
    clock: VirtualClock,
    *,
    outcomes: Sequence[Sequence[str] | str | None],
    trial_notes: Sequence[str] | None = None,
    mark_landing: Sequence[bool] | None = None,
    pause_during_trial_index: int | None = None,
    video_confirm_delay_s: float = 1.5,
) -> dict[str, Any]:
    expected = workflow.expected_trials
    if len(outcomes) != expected:
        raise ValueError("outcomes 数量应等于 expected_trials")
    notes = list(trial_notes or [""] * expected)
    landings = list(mark_landing) if mark_landing is not None else [True] * expected
    if len(landings) != expected:
        raise ValueError("mark_landing 数量应等于 expected_trials")

    workflow.start()
    device = SimulatedDevice(workflow, clock)
    device.advance(video_confirm_delay_s)
    workflow.confirm_video_start()
    device.advance(1.0)
    workflow.confirm_sync_start()

    for idx in range(expected):
        if idx > 0:
            device.advance(10.5)
            workflow.confirm_next_trial()
        device.advance(2.0)
        workflow.confirm_ready()
        device.advance(1.2)
        if landings[idx]:
            workflow.mark_landing("模拟记录者粗略标记（非精确接触时刻）")
        if pause_during_trial_index == idx:
            workflow.pause("模拟暂停：IMU 继续记录")
            device.advance(1.5)
            workflow.resume("模拟恢复流程推进")
            device.advance(4.0)
        else:
            device.advance(5.2)
        workflow.release_trial(note="模拟放行")
        device.advance(0.8)
        workflow.record_trial_outcome(outcomes[idx], note=notes[idx])

    device.advance(1.0)
    workflow.confirm_sync_end()
    device.advance(1.0)
    summary = workflow.confirm_video_stopped()
    device.advance(0.5)
    return summary


def run_demo_simulation(
    workspace_root: str | Path,
    *,
    start_utc: datetime | None = None,
    start_monotonic_ns: int = 1_000_000_000,
) -> dict[str, Any]:
    """在独立目录中运行模拟实验。"""
    root = Path(workspace_root)
    workspace = Workspace(root, data_source="simulated")
    clock = VirtualClock(
        start_monotonic_ns=start_monotonic_ns,
        start_utc=start_utc or datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc),
    )
    workbench = Workbench(workspace, clock)

    subject_s01 = {
        "subject_id": "S01",
        "height_cm": 175.0,
        "left_leg_cm": 85.0,
        "right_leg_cm": 86.0,
        "dominant_leg": "right",
        "footwear": "运动鞋（模拟）",
        "notes": "模拟被试信息，非真实个人数据",
    }
    subject_s02 = {
        "subject_id": "S02",
        "height_cm": 168.0,
        "left_leg_cm": 80.0,
        "right_leg_cm": 81.0,
        "dominant_leg": "unknown",
        "footwear": "",
        "notes": "模拟被试信息，非真实个人数据",
    }

    base_video = {"device": "模拟手机", "resolution": "1920x1080", "nominal_fps": 60}
    base_imu = {
        "configured_rate_hz": 100,
        "rate_configuration": "command_sent",
        "wear_orientation_note": "模拟说明：后腰正中，佩戴方向一致",
    }

    results: dict[str, Any] = {
        "mode": "simulated",
        "is_simulation": True,
        "workspace_root": str(root),
        "blocks": [],
    }

    wf1 = workbench.create_block(
        subject_s01,
        BlockRequest(
            subject_id="S01",
            collection_type="formal",
            support_leg="L",
            distance_ratio=0.5,
            expected_trials=5,
            actual_set_distance_cm=None,
            note="模拟正式组（5 次）",
            video_settings=base_video,
            imu_settings=base_imu,
        ),
    )
    sum1 = run_full_block(
        wf1,
        clock,
        outcomes=[
            ["normal_complete"],
            ["off_target", "compensatory_step"],
            ["unknown"],
            [],
            ["normal_complete"],
        ],
        trial_notes=["模拟：正常", "模拟：补偿落脚且偏离目标", "未知", "", "模拟：正常"],
        mark_landing=[True, True, True, False, True],
        pause_during_trial_index=2,
    )
    results["blocks"].append(sum1)

    workbench = Workbench(workspace, clock)

    wf2 = workbench.create_block(
        subject_s01,
        BlockRequest(
            subject_id="S01",
            collection_type="formal",
            support_leg="R",
            distance_ratio=1.0,
            expected_trials=1,
            actual_set_distance_cm=85.5,
            note="模拟单次短片段组",
            video_settings={},
            imu_settings=base_imu,
        ),
    )
    sum2 = run_full_block(wf2, clock, outcomes=[["normal_complete"]], trial_notes=["模拟单次完成"])
    results["blocks"].append(sum2)

    wf3 = workbench.create_block(
        subject_s02,
        BlockRequest(
            subject_id="S02",
            collection_type="pilot",
            support_leg="R",
            distance_ratio=0.75,
            expected_trials=5,
            note="模拟预实验组（紧急中止示例）",
            video_settings=base_video,
            imu_settings=base_imu,
        ),
    )
    wf3.start()
    device = SimulatedDevice(wf3, clock)
    device.advance(1.5)
    wf3.confirm_video_start()
    device.advance(1.0)
    wf3.confirm_sync_start()
    device.advance(2.0)
    wf3.confirm_ready()
    device.advance(1.2)
    wf3.mark_landing("模拟记录者粗略标记")
    device.advance(1.0)
    sum3 = wf3.abort("模拟被试不适，紧急中止（安全优先）", emergency=True)
    results["blocks"].append(sum3)

    results["progress_formal"] = workbench.progress("formal")
    results["progress_pilot"] = workbench.progress("pilot")

    video_dirs = []
    for block in results["blocks"]:
        vdir = Path(block["video_dir"])
        video_dirs.append(
            {
                "block_id": block["block_id"],
                "video_dir": str(vdir),
                "exists": vdir.is_dir(),
                "is_empty": vdir.is_dir() and not any(vdir.iterdir()),
            }
        )
    results["video_dirs"] = video_dirs
    return results
