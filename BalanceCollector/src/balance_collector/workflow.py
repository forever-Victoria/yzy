"""阶段 2 工作台核心：被试信息、条件、组流程状态机、事件/试次/文件保存与断点恢复。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable, Sequence

from . import SCHEMA_VERSION, __version__
from .clock import SystemClock
from .models import (
    COLLECTION_DIR_MAP,
    COLLECTION_LABELS_ZH,
    PlanConfig,
    ValidationError,
    compute_condition,
    normalize_outcomes,
    normalize_subject,
    SUGGESTED_SUBJECT_IDS,
)
from .session import AcquisitionSession, load_resume_state
from .storage import CaptureStore
from .workspace import BlockStorage, Workspace, atomic_write_json

# --------------------------------------------------------------------- 状态常量
STATE_CREATED = "CREATED"
STATE_AWAITING_VIDEO_START = "AWAITING_VIDEO_START_CONFIRM"
STATE_AWAITING_SYNC_START = "AWAITING_SYNC_START_CONFIRM"
STATE_TRIAL_READY = "TRIAL_READY"
STATE_TRIAL_JUMPING = "TRIAL_JUMPING"
STATE_TRIAL_RELEASE_PROMPTED = "TRIAL_RELEASE_PROMPTED"
STATE_TRIAL_REST = "TRIAL_REST"
STATE_AWAITING_SYNC_END = "AWAITING_SYNC_END_CONFIRM"
STATE_AWAITING_VIDEO_STOP = "AWAITING_VIDEO_STOP_CONFIRM"
STATE_COMPLETED = "COMPLETED"
STATE_ABORTED = "ABORTED"
STATE_EMERGENCY_ABORTED = "EMERGENCY_ABORTED"

ACTIVE_STATES = {
    STATE_CREATED,
    STATE_AWAITING_VIDEO_START,
    STATE_AWAITING_SYNC_START,
    STATE_TRIAL_READY,
    STATE_TRIAL_JUMPING,
    STATE_TRIAL_RELEASE_PROMPTED,
    STATE_TRIAL_REST,
    STATE_AWAITING_SYNC_END,
    STATE_AWAITING_VIDEO_STOP,
}
FINAL_STATES = {STATE_COMPLETED, STATE_ABORTED, STATE_EMERGENCY_ABORTED}
TRIAL_STARTED_STATES = {
    STATE_TRIAL_READY,
    STATE_TRIAL_JUMPING,
    STATE_TRIAL_RELEASE_PROMPTED,
}
MANIFEST_EVENT_LINK_KEYS = (
    "video_start_cue",
    "video_start_confirmed",
    "sync_start_cue",
    "sync_start_confirmed",
    "sync_end_cue",
    "sync_end_confirmed",
    "video_stop_cue",
    "video_stop_confirmed",
)

DEFAULT_MIN_HOLD_AFTER_LANDING_S = 5.0
DEFAULT_MIN_REST_S = 10.0
DEFAULT_WORKBENCH_TOOL_NAME = "BalanceCollector workbench"


class WorkflowError(RuntimeError):
    """状态机不允许的操作（重复点击、顺序错误、暂停中操作等）。"""


def _event_ref(event: dict[str, Any]) -> dict[str, Any]:
    return {
        "event_id": event["event_id"],
        "monotonic_ns": int(event["monotonic_ns"]),
        "utc_time": event["utc_time"],
    }


def _describe_condition(support_leg: str, ratio: float) -> str:
    leg = {"L": "左腿", "R": "右腿"}.get(support_leg, support_leg)
    pct = {0.5: "50%", 0.75: "75%", 1.0: "100%"}.get(ratio, str(ratio))
    return f"{leg} {pct}"


class BlockWorkflow:
    """单个组（短视频片段）的完整采集流程状态机。"""

    def __init__(
        self,
        *,
        workbench: "Workbench",
        block_dir: Path,
        storage: BlockStorage,
        metadata: dict[str, Any],
        manifest: dict[str, Any],
        clock: Any,
        session: AcquisitionSession | None = None,
    ) -> None:
        self.workbench = workbench
        self.workspace = workbench.workspace
        self.block_dir = Path(block_dir)
        self.imu_dir = self.block_dir / "imu"
        self.video_dir = self.block_dir / "video"
        self.storage = storage
        self.metadata = metadata
        self.manifest = manifest
        self.clock = clock
        self.session: AcquisitionSession | None = session

        self.block_id: str = metadata["block_id"]
        self.subject_id: str = metadata["subject_id"]
        self.recording_order: int = int(metadata["recording_order"])
        self.expected_trials: int = int(metadata["expected_trials"])
        self.support_leg: str = metadata["support_leg"]
        self.distance_ratio: float = float(metadata["distance_ratio"])
        self.target_distance_cm: float = float(metadata["target_distance_cm"])

        wf = metadata.get("workflow") or {}
        self.state: str = str(wf.get("state", STATE_CREATED))
        self.paused: bool = bool(wf.get("paused", False))
        self.current_trial_index: int = int(wf.get("current_trial_index", 0))
        self._trial_events: dict[str, Any] = {
            "ready": None,
            "jump": None,
            "landing": None,
            "release": None,
        }
        saved_events = wf.get("trial_events") or {}
        for key in self._trial_events:
            self._trial_events[key] = saved_events.get(key)
        self._rest_start_monotonic_ns: int | None = wf.get("rest_start_monotonic_ns")
        self._resumed_count: int = int(wf.get("resumed_count", 0))
        self.min_hold_after_landing_s: float = float(
            wf.get("min_hold_after_landing_s", DEFAULT_MIN_HOLD_AFTER_LANDING_S)
        )
        self.min_rest_s: float = float(wf.get("min_rest_s", DEFAULT_MIN_REST_S))

        self._completed_trials: int = int(metadata.get("completed_trials", 0))
        self._ended: bool = self.state in FINAL_STATES
        if metadata.get("start"):
            self._origin_monotonic_ns = int(metadata["start"]["monotonic_ns"])
        else:
            self._origin_monotonic_ns = int(
                (metadata.get("created") or {}).get("monotonic_ns", 0)
            )
        self._storage_closed = False

    # ------------------------------------------------------------------ 属性
    @property
    def ended(self) -> bool:
        return self._ended

    @property
    def completed_trials(self) -> int:
        return self._completed_trials

    @property
    def trial_id(self) -> str | None:
        if self.current_trial_index <= 0:
            return None
        return f"{self.block_id}_T{self.current_trial_index:02d}"

    @property
    def landing_marked(self) -> bool:
        return self._trial_events.get("landing") is not None

    @property
    def has_unmarked_landing(self) -> bool:
        return (
            self.state == STATE_TRIAL_JUMPING
            and self._trial_events.get("landing") is None
        )

    def _append_index_note(self, marker: str) -> None:
        rows = self.workspace.read_index()
        for row in rows:
            if row.get("block_id") == self.block_id:
                existing = str(row.get("note") or "")
                if marker and marker not in existing:
                    combined = f"{existing}；{marker}" if existing else marker
                    self._update_index(note=combined)
                return

    def mark_ble_disconnect(self, note: str = "BLE 连接意外断开") -> None:
        """真机采集期间 BLE 断开：记录技术异常、断连，并自动暂停流程推进。"""
        self._ensure_storage_open()
        if self._ended:
            return
        mono = self._now_ns()
        utc = self._now_utc()
        if self.session is not None and not self.session.ended:
            try:
                self.session.record_disconnect(
                    note, monotonic_ns=mono, utc_time=utc
                )
                self.session.add_note(f"技术异常：{note}（断连期间数据缺失，非连续采集）")
                self.session.flush()
            except Exception:
                pass
        marker = f"技术异常：{note}（数据存在空缺，非连续采集）"
        self.metadata.setdefault("technical_anomalies", []).append(
            f"{utc} {marker}"
        )
        self._log_event(
            "ble_disconnect",
            trial_id=self.trial_id or "",
            note=f"{marker}；自动暂停流程，等待记录者重新连接或中止本组",
            event_class="system",
        )
        self._append_index_note(marker)
        if not self.paused:
            self.pause("BLE 连接断开，自动暂停流程推进")
        else:
            self._persist()

    def mark_ble_reconnect(self, note: str = "") -> None:
        """断连后重新连接：明确记录此前中断仍存在，不把数据冒充连续采集。"""
        self._ensure_storage_open()
        if self._ended:
            return
        mono = self._now_ns()
        utc = self._now_utc()
        msg = "BLE 已重新连接；此前断连造成的数据空缺仍保留，不视为连续采集"
        if note:
            msg += f"；{note}"
        if self.session is not None and not self.session.ended:
            try:
                self.session.add_note(f"{utc} {msg}")
                self.session.flush()
            except Exception:
                pass
        self.metadata.setdefault("technical_anomalies", []).append(f"{utc} {msg}")
        self._log_event(
            "ble_reconnect",
            trial_id=self.trial_id or "",
            note=msg,
            event_class="system",
        )
        self._append_index_note("BLE 已重连（此前中断仍记录，非连续采集）")
        self._persist()

    def add_experiment_note(self, text: str) -> None:
        """保存记录者在右侧填写的本组实验备注。"""
        self._ensure_storage_open()
        content = str(text or "").strip()
        if not content:
            return
        utc = self._now_utc()
        self.metadata.setdefault("experiment_notes", []).append(
            {"utc": utc, "note": content}
        )
        self._persist()

    def current_prompt(self) -> str:
        """给记录者看的大字当前指令文本。"""
        if self.state == STATE_CREATED:
            return "请准备开始本组采集"
        if self.state == STATE_AWAITING_VIDEO_START:
            return "请开始录制视频"
        if self.state == STATE_AWAITING_SYNC_START:
            return "请让被试双脚站稳，轻微前倾并回正两次"
        if self.state == STATE_TRIAL_READY:
            return f"第 {self.current_trial_index}/{self.expected_trials} 次：请准备（单腿站立约 2 秒）"
        if self.state == STATE_TRIAL_JUMPING:
            return "请向前跳跃（同腿起跳、同腿落地），落地后保持单腿站立至少 5 秒"
        if self.state == STATE_TRIAL_RELEASE_PROMPTED:
            return "可以放脚，休息；请填写本次情况"
        if self.state == STATE_TRIAL_REST:
            return "休息中，下一次由记录者确认开始"
        if self.state == STATE_AWAITING_SYNC_END:
            return "请让被试双脚站稳，再次轻微前倾并回正两次"
        if self.state == STATE_AWAITING_VIDEO_STOP:
            return "请停止录制视频"
        if self.state == STATE_COMPLETED:
            return "本组采集完成"
        if self.state == STATE_EMERGENCY_ABORTED:
            return "本组已紧急中止（已保留已有数据）"
        if self.state == STATE_ABORTED:
            return "本组已中止（已保留已有数据）"
        return ""

    # ------------------------------------------------------------------ 内部工具
    def _now_ns(self) -> int:
        return int(self.clock.monotonic_ns())

    def _now_utc(self) -> str:
        return str(self.clock.utc_iso())

    def _ensure_storage_open(self) -> None:
        if self._storage_closed:
            raise WorkflowError("本组文件已关闭（流程已结束），不能再修改")

    def _ensure_can_act(self, expected_state: str | Sequence[str], action: str) -> None:
        self._ensure_storage_open()
        if self._ended:
            raise WorkflowError(f"本组流程已结束（{self.state}），不能执行：{action}")
        if self.paused:
            raise WorkflowError(f"流程已暂停，请先恢复后再执行：{action}")
        allowed = (expected_state,) if isinstance(expected_state, str) else tuple(expected_state)
        if self.state not in allowed:
            raise WorkflowError(
                f"当前状态 {self.state} 不允许执行“{action}”（需要状态：{', '.join(allowed)}）"
            )

    def _refresh_actual_condition_order(self) -> None:
        rows = []
        for row in self.workspace.read_index():
            if row.get("subject_id") != self.subject_id:
                continue
            rows.append(
                {
                    "recording_order": row["recording_order"],
                    "block_id": row["block_id"],
                    "collection_type": row["collection_type"],
                    "support_leg": row["support_leg"],
                    "distance_ratio": row["distance_ratio"],
                    "target_distance_cm": row["target_distance_cm"],
                    "status": row["status"],
                }
            )
        self.metadata["actual_condition_order"] = rows

    def _persist(self) -> None:
        self._ensure_storage_open()
        self.metadata["completed_trials"] = self._completed_trials
        self.metadata["workflow"] = {
            "state": self.state,
            "paused": self.paused,
            "current_trial_index": self.current_trial_index,
            "trial_events": self._trial_events,
            "rest_start_monotonic_ns": self._rest_start_monotonic_ns,
            "resumed_count": self._resumed_count,
            "min_hold_after_landing_s": self.min_hold_after_landing_s,
            "min_rest_s": self.min_rest_s,
        }
        self._refresh_actual_condition_order()
        self.storage.save_metadata(self.metadata)
        self.storage.save_manifest(self.manifest)

    def _update_index(self, **fields: Any) -> None:
        fields.setdefault("updated_utc", self._now_utc())
        self.workspace.update_index(self.block_id, **fields)

    def _log_event(
        self,
        event_type: str,
        *,
        trial_id: str = "",
        note: str = "",
        event_class: str = "system",
    ) -> dict[str, Any]:
        mono = self._now_ns()
        utc = self._now_utc()
        elapsed = (mono - self._origin_monotonic_ns) / 1e9
        row = self.storage.append_event(
            block_id=self.block_id,
            trial_id=trial_id,
            event_type=event_type,
            monotonic_ns=mono,
            utc_time=utc,
            elapsed_s=elapsed,
            note=note,
            event_class=event_class,
        )
        event = {
            "event_id": row["event_id"],
            "block_id": self.block_id,
            "trial_id": trial_id,
            "event_type": event_type,
            "monotonic_ns": mono,
            "utc_time": utc,
            "elapsed_s": elapsed,
            "note": note,
            "event_class": event_class,
        }
        if event_type in MANIFEST_EVENT_LINK_KEYS:
            links = self.manifest.setdefault("event_links", {})
            links[event_type] = _event_ref(event)
        return event

    # ------------------------------------------------------------------ 开始采集
    def start(self) -> dict[str, Any]:
        """开始本组 IMU 记录并发出“请开始录制视频”提示。"""
        self._ensure_can_act(STATE_CREATED, "开始本组采集")
        if self.session is not None:
            raise WorkflowError("IMU 记录已经启动")

        imu_meta = self.metadata["imu"]
        try:
            store = CaptureStore(self.imu_dir, allow_existing_empty_dir=True)
        except Exception as exc:  # noqa: BLE001
            raise WorkflowError(f"无法在本组 imu/ 目录创建采集文件：{exc}") from exc
        try:
            session = AcquisitionSession(
                store,
                device_info=imu_meta.get("device") or {},
                configured_rate_hz=imu_meta.get("configured_rate_hz"),
                rate_configuration=imu_meta.get("rate_configuration", "unchanged_device_default"),
                notes=[
                    "阶段 2 工作台采集（单独组目录）。",
                    *self.metadata.get("notes", []),
                ],
                clock=self.clock,
                tool_name=DEFAULT_WORKBENCH_TOOL_NAME,
                mode=imu_meta.get("mode", "real_ble"),
                data_source=self.workspace.data_source,
            )
        except Exception as exc:
            store.close()
            raise WorkflowError(f"无法初始化 IMU 采集会话：{exc}") from exc

        self.session = session
        self._origin_monotonic_ns = int(session.start_monotonic_ns)
        self.metadata["start"] = {
            "monotonic_ns": int(session.start_monotonic_ns),
            "utc": session.start_utc,
        }
        self.metadata["status"] = "recording"
        imu_start = self._log_event(
            "imu_recording_start",
            note="开始本组 IMU 原始记录（此后所有事件与 IMU 同组时间基准）",
            event_class="system",
        )
        self.metadata.setdefault("event_refs", {})["imu_recording_start"] = _event_ref(imu_start)
        self._update_index(
            status="recording",
            video_start_confirmed=False,
            video_stop_confirmed=False,
        )
        if not self.metadata.get("video_enabled", True):
            # 熟悉练习/预实验可不录像：不产生视频/同步提示事件，直接进入第 1 次试次
            ready_event = self._begin_trial(1)
            self._persist()
            return {
                "prompt": self.current_prompt(),
                "imu_recording_start": imu_start,
                "ready_cue": ready_event,
            }
        self.state = STATE_AWAITING_VIDEO_START
        video_cue = self._log_event(
            "video_start_cue",
            note="提示记录者手动开始录制手机视频（本工具不控制摄像头，请按“视频已开始”确认）",
            event_class="cue",
        )
        self._persist()
        return {
            "prompt": self.current_prompt(),
            "imu_recording_start": imu_start,
            "video_start_cue": video_cue,
        }

    # ------------------------------------------------------------------ 视频开始
    def confirm_video_start(self) -> dict[str, Any]:
        self._ensure_can_act(STATE_AWAITING_VIDEO_START, "确认视频已开始")
        confirmed = self._log_event(
            "video_start_confirmed",
            note="记录者确认已手动开始手机录像（人工确认时间，不是视频第 0 帧时间）",
            event_class="operator",
        )
        self.metadata["video_start_confirmed"] = True
        self.manifest["video_start_confirmed"] = True
        self.manifest["event_links"]["video_start_confirmed"] = _event_ref(confirmed)
        self._update_index(video_start_confirmed=True)
        self.state = STATE_AWAITING_SYNC_START
        sync_cue = self._log_event(
            "sync_start_cue",
            note="开始同步动作提示：双脚站稳，轻微前倾并回正两次（不自动分析）",
            event_class="cue",
        )
        self._persist()
        return {"prompt": self.current_prompt(), "event": sync_cue, "confirmed": confirmed}

    # ------------------------------------------------------------------ 同步动作与试次
    def confirm_sync_start(self) -> dict[str, Any]:
        self._ensure_can_act(STATE_AWAITING_SYNC_START, "确认开始同步动作完成")
        confirmed = self._log_event(
            "sync_start_confirmed",
            note="记录者确认开始同步动作完成",
            event_class="operator",
        )
        ready_event = self._begin_trial(1)
        self._persist()
        return {
            "prompt": self.current_prompt(),
            "confirmed": confirmed,
            "ready_cue": ready_event,
        }

    def _begin_trial(self, index: int) -> dict[str, Any]:
        self.current_trial_index = index
        self._trial_events = {"ready": None, "jump": None, "landing": None, "release": None}
        self._rest_start_monotonic_ns = None
        trial_id = self.trial_id or ""
        event = self._log_event(
            "ready_cue",
            trial_id=trial_id,
            note=f"第 {index}/{self.expected_trials} 次：请准备（单腿站立约 2 秒）",
            event_class="cue",
        )
        self._trial_events["ready"] = _event_ref(event)
        self.state = STATE_TRIAL_READY
        return event

    def confirm_ready(self) -> dict[str, Any]:
        self._ensure_can_act(STATE_TRIAL_READY, "确认被试已准备好")
        event = self._log_event(
            "jump_cue",
            trial_id=self.trial_id or "",
            note="提示向前跳跃：同腿起跳、同腿落地，落地后保持单腿站立至少 5 秒",
            event_class="cue",
        )
        self._trial_events["jump"] = _event_ref(event)
        self.state = STATE_TRIAL_JUMPING
        self._persist()
        return {"prompt": self.current_prompt(), "jump_cue": event}

    def mark_landing(self, note: str = "") -> dict[str, Any]:
        """记录者按键作为粗略落地时间标记（可选；不是精确接触时刻）。"""
        self._ensure_can_act(STATE_TRIAL_JUMPING, "标记落地")
        if self._trial_events.get("landing") is not None:
            raise WorkflowError("本次试次已记录过落地标记，不能重复标记")
        full_note = "记录者粗略按键标记落地，不是精确落地接触时刻"
        if note:
            full_note += f"；备注：{note}"
        event = self._log_event(
            "landing_operator_mark",
            trial_id=self.trial_id or "",
            note=full_note,
            event_class="operator_mark",
        )
        self._trial_events["landing"] = _event_ref(event)
        self._persist()
        return {"prompt": self.current_prompt(), "landing_mark": event}

    def release_status(self) -> dict[str, Any]:
        """查询现在是否可以发出“可以放脚，休息”提示。"""
        if self.state != STATE_TRIAL_JUMPING:
            return {
                "allowed": False,
                "landing_marked": self._trial_events.get("landing") is not None,
                "remaining_s": None,
                "message": "当前状态不在跳跃保持阶段",
            }
        landing = self._trial_events.get("landing")
        if landing is None:
            return {
                "allowed": True,
                "landing_marked": False,
                "remaining_s": 0.0,
                "message": "未记录落地标记：可手动放行，但无法确认落地后满 5 秒（将在事件备注中说明）",
            }
        elapsed = (self._now_ns() - int(landing["monotonic_ns"])) / 1e9
        remaining = max(0.0, self.min_hold_after_landing_s - elapsed)
        if remaining > 0:
            return {
                "allowed": False,
                "landing_marked": True,
                "remaining_s": round(remaining, 3),
                "message": f"记录者标记落地后需保留至少 {self.min_hold_after_landing_s:g} 秒，还差 {remaining:.1f} 秒",
            }
        return {
            "allowed": True,
            "landing_marked": True,
            "remaining_s": 0.0,
            "message": "已满足落地后保持时长",
        }

    def release_trial(self, note: str = "", force: bool = False) -> dict[str, Any]:
        self._ensure_can_act(STATE_TRIAL_JUMPING, "发出放脚/休息提示")
        status = self.release_status()
        extra_notes: list[str] = []
        landing = self._trial_events.get("landing")
        if landing is None:
            extra_notes.append("未记录落地标记（不能确认落地后满5秒）")
        elif not status["allowed"]:
            if not force:
                raise WorkflowError(
                    f"记录者标记落地后未满 {self.min_hold_after_landing_s:g} 秒"
                    f"（还差 {status['remaining_s']:.1f} 秒），请延后放行；"
                    "如因失衡/不适等情况需提前，请使用强制放行"
                )
            extra_notes.append("未满落地后保持时长强制放行")
        full_note = "提示可以放脚、休息"
        if note:
            full_note += f"；备注：{note}"
        if extra_notes:
            full_note += "；" + "；".join(extra_notes)
        event = self._log_event(
            "release_cue",
            trial_id=self.trial_id or "",
            note=full_note,
            event_class="cue",
        )
        self._trial_events["release"] = _event_ref(event)
        self.state = STATE_TRIAL_RELEASE_PROMPTED
        self._persist()
        return {"prompt": self.current_prompt(), "release_cue": event}

    def record_trial_outcome(
        self,
        outcomes: Iterable[str] | str | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        self._ensure_can_act(STATE_TRIAL_RELEASE_PROMPTED, "填写本次试次情况")
        normalized_outcomes = normalize_outcomes(outcomes)
        trial_id = self.trial_id or ""
        end_event = self._log_event(
            "trial_end",
            trial_id=trial_id,
            note="记录者完成本次试次情况填写" + (f"：{note}" if note else ""),
            event_class="operator",
        )
        ready = self._trial_events.get("ready") or {}
        jump = self._trial_events.get("jump") or {}
        landing = self._trial_events.get("landing") or {}
        release = self._trial_events.get("release") or {}

        def _id(ref: dict[str, Any]) -> str:
            return str(ref.get("event_id", "")) if ref else ""

        def _ns(ref: dict[str, Any]) -> str:
            return str(ref.get("monotonic_ns", "")) if ref else ""

        row = {
            "trial_id": trial_id,
            "block_id": self.block_id,
            "trial_index": self.current_trial_index,
            "support_leg": self.support_leg,
            "distance_ratio": self.distance_ratio,
            "target_distance_cm": self.target_distance_cm,
            "outcomes": normalized_outcomes,
            "operator_note": note,
            "trial_state": "completed",
            "ready_cue_event_id": _id(ready),
            "ready_cue_monotonic_ns": _ns(ready),
            "jump_cue_event_id": _id(jump),
            "jump_cue_monotonic_ns": _ns(jump),
            "landing_mark_event_id": _id(landing),
            "landing_mark_monotonic_ns": _ns(landing),
            "release_cue_event_id": _id(release),
            "release_cue_monotonic_ns": _ns(release),
            "trial_end_event_id": end_event["event_id"],
            "trial_end_monotonic_ns": str(end_event["monotonic_ns"]),
        }
        self.storage.append_trial(row)
        self._completed_trials += 1
        self._update_index(completed_trials=self._completed_trials)

        result: dict[str, Any] = {"trial_row": row, "trial_end": end_event}
        if self.current_trial_index < self.expected_trials:
            rest_event = self._log_event(
                "rest_start",
                note="进入组内休息；下一次由记录者确认开始（IMU 持续记录）",
                event_class="flow",
            )
            self._rest_start_monotonic_ns = int(rest_event["monotonic_ns"])
            self.state = STATE_TRIAL_REST
            result["rest_start"] = rest_event
        else:
            if not self.metadata.get("video_enabled", True):
                # 未录像的熟悉练习/预实验：跳过结束同步动作与录像停止提示，直接结束本组
                stop_event = self._log_event(
                    "imu_recording_stop",
                    note=(
                        f"本组结束（未录像，熟悉练习/预实验），完成 "
                        f"{self._completed_trials}/{self.expected_trials} 次，停止 IMU 保存"
                    ),
                    event_class="system",
                )
                self.metadata.setdefault("event_refs", {})["imu_recording_stop"] = _event_ref(
                    stop_event
                )
                if self.session is not None:
                    payload = self.session.finish(
                        "completed",
                        note=(
                            f"本组结束（未录像），完成 "
                            f"{self._completed_trials}/{self.expected_trials} 次"
                        ),
                        end_monotonic_ns=stop_event["monotonic_ns"],
                        end_utc=stop_event["utc_time"],
                    )
                    self.metadata["imu"]["measured"] = {
                        "valid_samples": payload["counts"]["valid_samples"],
                        "notifications": payload["counts"]["notifications"],
                        "parse_anomalies": payload["counts"]["parse_anomalies"],
                        "average_valid_sample_rate_hz": payload["measured"][
                            "average_valid_sample_rate_hz"
                        ],
                        "max_notification_gap_s": payload["measured"][
                            "max_notification_gap_s"
                        ],
                        "long_notification_gaps": len(
                            payload["measured"]["long_notification_gaps"]
                        ),
                        "interruptions": len(payload.get("interruptions") or []),
                    }
                    self.session = None
                self.metadata["status"] = "completed"
                self.metadata["end"] = {
                    "monotonic_ns": stop_event["monotonic_ns"],
                    "utc": stop_event["utc_time"],
                    "elapsed_s": stop_event["elapsed_s"],
                }
                self.state = STATE_COMPLETED
                self._ended = True
                self.paused = False
                self._update_index(
                    status="completed",
                    completed_trials=self._completed_trials,
                    video_start_confirmed=False,
                    video_stop_confirmed=False,
                )
                self._persist()
                self._close_storage()
                result["completed_without_video"] = True
                result["summary"] = self.summary()
            else:
                self.state = STATE_AWAITING_SYNC_END
                sync_end_cue = self._log_event(
                    "sync_end_cue",
                    note="结束同步动作提示：双脚站稳，再次轻微前倾并回正两次（不自动分析）",
                    event_class="cue",
                )
                result["sync_end_cue"] = sync_end_cue
        if not self._ended:
            self._persist()
        result["prompt"] = self.current_prompt()
        return result

    def rest_status(self) -> dict[str, Any]:
        if self.state != STATE_TRIAL_REST:
            return {"allowed": False, "remaining_s": None, "message": "当前不在组内休息阶段"}
        if self._rest_start_monotonic_ns is None:
            return {"allowed": True, "remaining_s": 0.0, "message": "可开始下一次"}
        elapsed = (self._now_ns() - int(self._rest_start_monotonic_ns)) / 1e9
        remaining = max(0.0, self.min_rest_s - elapsed)
        if remaining > 0:
            return {
                "allowed": False,
                "remaining_s": round(remaining, 3),
                "message": f"建议休息约 {self.min_rest_s:g} 秒，还差 {remaining:.1f} 秒（可延长，由记录者确认开始）",
            }
        return {"allowed": True, "remaining_s": 0.0, "message": "休息时间已足够，可由记录者确认开始下一次"}

    def confirm_next_trial(self, force: bool = False) -> dict[str, Any]:
        self._ensure_can_act(STATE_TRIAL_REST, "开始下一次试次")
        status = self.rest_status()
        if not status["allowed"] and not force:
            raise WorkflowError(
                f"休息时间未满 {self.min_rest_s:g} 秒（还差 {status['remaining_s']:.1f} 秒）；"
                "可继续休息，或确认提前开始"
            )
        ready_event = self._begin_trial(self.current_trial_index + 1)
        self._persist()
        return {"prompt": self.current_prompt(), "ready_cue": ready_event}

    # ------------------------------------------------------------------ 结束流程
    def confirm_sync_end(self) -> dict[str, Any]:
        self._ensure_can_act(STATE_AWAITING_SYNC_END, "确认结束同步动作完成")
        confirmed = self._log_event(
            "sync_end_confirmed",
            note="记录者确认结束同步动作完成",
            event_class="operator",
        )
        stop_cue = self._log_event(
            "video_stop_cue",
            note="提示记录者手动停止手机录像；确认后结束本组 IMU 保存",
            event_class="cue",
        )
        self.state = STATE_AWAITING_VIDEO_STOP
        self._persist()
        return {"prompt": self.current_prompt(), "confirmed": confirmed, "video_stop_cue": stop_cue}

    def confirm_video_stopped(self) -> dict[str, Any]:
        self._ensure_can_act(STATE_AWAITING_VIDEO_STOP, "确认视频已停止")
        confirmed = self._log_event(
            "video_stop_confirmed",
            note="记录者确认已手动停止手机录像（人工确认时间，不是视频最后一帧时间）",
            event_class="operator",
        )
        self.metadata["video_stop_confirmed"] = True
        self.manifest["video_stop_confirmed"] = True
        self.manifest["event_links"]["video_stop_confirmed"] = _event_ref(confirmed)
        self._update_index(video_stop_confirmed=True)

        stop_event = self._log_event(
            "imu_recording_stop",
            note=f"本组正常结束，完成 {self._completed_trials}/{self.expected_trials} 次，停止 IMU 保存",
            event_class="system",
        )
        self.metadata.setdefault("event_refs", {})["imu_recording_stop"] = _event_ref(stop_event)

        quality_summary: dict[str, Any] | None = None
        if self.session is not None:
            payload = self.session.finish(
                "completed",
                note=f"本组正常结束，完成 {self._completed_trials}/{self.expected_trials} 次",
                end_monotonic_ns=stop_event["monotonic_ns"],
                end_utc=stop_event["utc_time"],
            )
            quality_summary = {
                "valid_samples": payload["counts"]["valid_samples"],
                "notifications": payload["counts"]["notifications"],
                "parse_anomalies": payload["counts"]["parse_anomalies"],
                "average_valid_sample_rate_hz": payload["measured"][
                    "average_valid_sample_rate_hz"
                ],
                "max_notification_gap_s": payload["measured"]["max_notification_gap_s"],
                "long_notification_gaps": len(
                    payload["measured"]["long_notification_gaps"]
                ),
                "interruptions": len(payload.get("interruptions") or []),
            }
            self.metadata["imu"]["measured"] = quality_summary
            self.session = None

        self.metadata["status"] = "completed"
        self.metadata["video_start_confirmed"] = True
        self.metadata["video_stop_confirmed"] = True
        self.metadata["end"] = {
            "monotonic_ns": stop_event["monotonic_ns"],
            "utc": stop_event["utc_time"],
            "elapsed_s": stop_event["elapsed_s"],
        }
        self.state = STATE_COMPLETED
        self._ended = True
        self.paused = False
        self._update_index(status="completed", completed_trials=self._completed_trials)
        self._persist()
        self._close_storage()
        return self.summary()

    # ------------------------------------------------------------------ 暂停/中止
    def pause(self, note: str = "") -> dict[str, Any]:
        self._ensure_storage_open()
        if self._ended:
            raise WorkflowError("本组流程已结束，不能暂停")
        if self.paused:
            raise WorkflowError("流程已处于暂停状态，不能重复暂停")
        event = self._log_event(
            "pause",
            trial_id=self.trial_id or "",
            note=(f"暂停流程推进（IMU/视频如仍在录制则继续保存）：{note}" if note else "暂停流程推进（IMU/视频如仍在录制则继续保存）"),
            event_class="operator",
        )
        self.paused = True
        self._persist()
        return {"paused": True, "event": event, "prompt": self.current_prompt()}

    def resume(self, note: str = "") -> dict[str, Any]:
        self._ensure_storage_open()
        if self._ended:
            raise WorkflowError("本组流程已结束，不能恢复")
        if not self.paused:
            raise WorkflowError("流程当前未暂停，不能重复恢复")
        event = self._log_event(
            "resume",
            trial_id=self.trial_id or "",
            note=(f"恢复流程推进：{note}" if note else "恢复流程推进"),
            event_class="operator",
        )
        self.paused = False
        self._persist()
        return {"paused": False, "event": event, "prompt": self.current_prompt()}

    def abort(self, note: str = "", emergency: bool = False) -> dict[str, Any]:
        self._ensure_storage_open()
        if self._ended:
            raise WorkflowError("本组流程已结束，不能重复中止")
        status = "emergency_aborted" if emergency else "aborted"
        final_state = STATE_EMERGENCY_ABORTED if emergency else STATE_ABORTED
        label = "紧急中止" if emergency else "中止"
        reason = note.strip() or ("被试不适/安全优先等紧急情况" if emergency else "记录者中止本组")

        # 正在进行中的试次保留“未完成/中断”记录
        if self.state in TRIAL_STARTED_STATES and self.current_trial_index >= 1:
            ready = self._trial_events.get("ready") or {}
            jump = self._trial_events.get("jump") or {}
            landing = self._trial_events.get("landing") or {}
            release = self._trial_events.get("release") or {}

            def _id(ref: dict[str, Any]) -> str:
                return str(ref.get("event_id", "")) if ref else ""

            def _ns(ref: dict[str, Any]) -> str:
                return str(ref.get("monotonic_ns", "")) if ref else ""

            self.storage.append_trial(
                {
                    "trial_id": self.trial_id or "",
                    "block_id": self.block_id,
                    "trial_index": self.current_trial_index,
                    "support_leg": self.support_leg,
                    "distance_ratio": self.distance_ratio,
                    "target_distance_cm": self.target_distance_cm,
                    "outcomes": "",
                    "operator_note": f"{label}时中断：{reason}",
                    "trial_state": "interrupted",
                    "ready_cue_event_id": _id(ready),
                    "ready_cue_monotonic_ns": _ns(ready),
                    "jump_cue_event_id": _id(jump),
                    "jump_cue_monotonic_ns": _ns(jump),
                    "landing_mark_event_id": _id(landing),
                    "landing_mark_monotonic_ns": _ns(landing),
                    "release_cue_event_id": _id(release),
                    "release_cue_monotonic_ns": _ns(release),
                    "trial_end_event_id": "",
                    "trial_end_monotonic_ns": "",
                }
            )

        abort_event = self._log_event(
            "abort",
            trial_id=self.trial_id or "",
            note=f"{label}：{reason}（安全优先：可直接停止，不要求完成剩余同步动作）",
            event_class="operator",
        )
        end_ref = abort_event
        if self.session is not None:
            stop_event = self._log_event(
                "imu_recording_stop",
                note=f"{label}时停止 IMU 保存，保留已采数据",
                event_class="system",
            )
            end_ref = stop_event
            self.metadata.setdefault("event_refs", {})["imu_recording_stop"] = _event_ref(
                stop_event
            )
            self.session.finish(
                status,
                note=f"{label}：{reason}",
                end_monotonic_ns=stop_event["monotonic_ns"],
                end_utc=stop_event["utc_time"],
            )
            self.session = None

        self.metadata["status"] = status
        self.metadata["abort_reason"] = reason
        self.metadata["abort_type"] = "emergency" if emergency else "normal"
        self.metadata["end"] = {
            "monotonic_ns": end_ref["monotonic_ns"],
            "utc": end_ref["utc_time"],
            "elapsed_s": end_ref["elapsed_s"],
        }
        if emergency:
            self.metadata.setdefault("technical_anomalies", []).append(f"紧急中止：{reason}")
        self.manifest.setdefault("notes", []).append(
            f"{label}：{reason}；video_start_confirmed={self.metadata.get('video_start_confirmed', False)}，"
            f"video_stop_confirmed={self.metadata.get('video_stop_confirmed', False)}"
        )
        self.state = final_state
        self._ended = True
        self.paused = False

        index_rows = self.workspace.read_index()
        existing_note = ""
        for row in index_rows:
            if row.get("block_id") == self.block_id:
                existing_note = str(row.get("note") or "")
                break
        status_note = f"{label}：{reason}"
        combined_note = existing_note if status_note in existing_note else (
            f"{existing_note}；{status_note}" if existing_note else status_note
        )
        self._update_index(
            status=status,
            completed_trials=self._completed_trials,
            video_start_confirmed=bool(self.metadata.get("video_start_confirmed", False)),
            video_stop_confirmed=bool(self.metadata.get("video_stop_confirmed", False)),
            note=combined_note,
        )
        self._persist()
        self._close_storage()
        return {
            **self.summary(),
            "abort_event": abort_event,
        }

    def _close_storage(self) -> None:
        if not self._storage_closed:
            self.storage.close()
            self._storage_closed = True

    def close(self) -> None:
        self._close_storage()

    # ------------------------------------------------------------------ IMU 接入
    def on_imu_notification(self, data: bytes) -> bool:
        """把一条 BLE 通知送入本组 IMU 记录；会话不可用时返回 False。"""
        if self.session is None or self.session.ended or self._ended:
            return False
        self.session.on_notification(bytes(data))
        return True

    def flush_imu(self) -> None:
        if self.session is not None and not self.session.ended:
            self.session.flush()

    def imu_snapshot(self) -> dict[str, Any] | None:
        if self.session is None:
            return None
        return self.session.snapshot()

    # ------------------------------------------------------------------ 摘要
    def summary(self) -> dict[str, Any]:
        return {
            "block_id": self.block_id,
            "subject_id": self.subject_id,
            "recording_order": self.recording_order,
            "block_dir": str(self.block_dir),
            "imu_dir": str(self.imu_dir),
            "video_dir": str(self.video_dir),
            "status": self.metadata.get("status"),
            "state": self.state,
            "expected_trials": self.expected_trials,
            "completed_trials": self._completed_trials,
            "data_source": self.workspace.data_source,
            "is_simulation": self.workspace.is_simulation,
        }


class Workbench:
    """工作台核心引擎（阶段 3 桌面界面直接调用本类）。"""

    def __init__(self, workspace: Workspace, clock: Any | None = None) -> None:
        self.workspace = workspace
        self.clock = clock or SystemClock()

    # ------------------------------------------------------------------ 被试
    def update_subject(self, subject_data: dict[str, Any]) -> dict[str, Any]:
        """校验并更新已有 subject.json（不修改历史组的 metadata 快照）。"""
        info = normalize_subject(subject_data)
        paths = self.workspace.list_subject_files(info["subject_id"])
        if not paths:
            raise WorkflowError(
                f"工作区中不存在被试 {info['subject_id']} 的 subject.json；请先创建该被试的组"
            )
        updated_utc = self.clock.utc_iso()
        for path in paths:
            import json

            payload = json.loads(path.read_text(encoding="utf-8"))
            payload.update(
                {
                    "schema_version": SCHEMA_VERSION,
                    "data_source": self.workspace.data_source,
                    "is_simulation": self.workspace.is_simulation,
                    "subject_id": info["subject_id"],
                    "height_cm": info["height_cm"],
                    "left_leg_cm": info["left_leg_cm"],
                    "right_leg_cm": info["right_leg_cm"],
                    "dominant_leg": info["dominant_leg"],
                    "footwear": info["footwear"],
                    "notes": info["notes"],
                    "updated_utc": updated_utc,
                }
            )
            atomic_write_json(path, payload)
        return info

    def save_subject(
        self, subject_data: dict[str, Any], *, collection_type: str = "formal"
    ) -> dict[str, Any]:
        """校验并保存被试信息：已有 subject.json 则更新全部副本，否则新建到指定集合目录。"""
        info = normalize_subject(subject_data)
        if self.workspace.list_subject_files(info["subject_id"]):
            return self.update_subject(info)
        self.workspace.save_subject_json(
            collection_type, info, updated_utc=self.clock.utc_iso()
        )
        return info

    def _resolve_imu_settings(self, req: dict[str, Any]) -> dict[str, Any]:
        imu = dict(req["imu_settings"])
        if self.workspace.is_simulation:
            imu["mode"] = "simulated"
            imu["data_source"] = "simulated"
            if not imu["device"].get("name"):
                imu["device"] = {
                    "name": "SIMULATED_IMU",
                    "address": "SIMULATED",
                    "notify_uuid": "SIMULATED",
                    "write_uuid": None,
                }
        else:
            imu["mode"] = "real_ble"
            imu["data_source"] = "real_device"
        return imu

    def create_block(
        self,
        subject_data: dict[str, Any],
        request: Any,
    ) -> BlockWorkflow:
        """创建唯一组、先建 imu/ 再建空 video/、登记全局拍摄顺序与初始元数据。"""
        from .models import BlockRequest

        if isinstance(request, BlockRequest):
            req = request.normalized()
        elif isinstance(request, dict):
            req = BlockRequest(**{k: v for k, v in request.items() if k != "subject_id"},
                               subject_id=request.get("subject_id", subject_data.get("subject_id", ""))).normalized()
        else:
            raise ValidationError("request 必须是 BlockRequest 或字典")
        subject_info = normalize_subject(subject_data)
        if req["subject_id"] != subject_info["subject_id"]:
            raise ValidationError("BlockRequest.subject_id 与被试信息不一致")

        condition = compute_condition(subject_info, req)
        ct = req["collection_type"]
        video_settings = req["video_settings"]
        video_enabled = bool(req.get("video_enabled", True))
        imu_settings = self._resolve_imu_settings(req)
        if not video_enabled:
            base_note = req["note"]
            req["note"] = (
                f"{base_note}；未录像（熟悉练习/预实验）"
                if base_note
                else "未录像（熟悉练习/预实验）"
            )

        block_id = self.workspace.next_block_id(subject_info["subject_id"])
        recording_order = self.workspace.next_recording_order()
        block_dir = self.workspace.block_dir_for(
            ct, subject_info["subject_id"], block_id
        )
        subject_dir = block_dir.parent
        subject_dir.mkdir(parents=True, exist_ok=True)
        # 按要求：先创建本组目录与 imu/，再创建真正的空 video/ 目录
        block_dir.mkdir(parents=True, exist_ok=False)
        imu_dir = block_dir / "imu"
        video_dir = block_dir / "video"
        imu_dir.mkdir(exist_ok=False)
        video_dir.mkdir(exist_ok=False)  # 空目录：不写入任何占位文件
        storage = BlockStorage(block_dir, existing=False)

        now_ns = int(self.clock.monotonic_ns())
        now_utc = self.clock.utc_iso()

        # 先写 subject.json（最新基本信息）；历史组用 metadata 快照保持当时参数
        self.workspace.save_subject_json(ct, subject_info, updated_utc=now_utc)

        video_dir_rel = self.workspace.relative_path(video_dir)
        imu_dir_rel = self.workspace.relative_path(imu_dir)
        index_row = {
            "recording_order": recording_order,
            "block_id": block_id,
            "subject_id": subject_info["subject_id"],
            "collection_type": ct,
            "support_leg": condition["support_leg"],
            "distance_ratio": condition["distance_ratio"],
            "target_distance_cm": condition["target_distance_cm"],
            "video_dir": video_dir_rel,
            "video_start_confirmed": False,
            "video_stop_confirmed": False,
            "status": "created",
            "note": req["note"],
            "data_source": self.workspace.data_source,
            "expected_trials": req["expected_trials"],
            "completed_trials": 0,
            "created_utc": now_utc,
            "updated_utc": now_utc,
            "imu_dir": imu_dir_rel,
        }
        self.workspace.upsert_index_row(index_row)

        plan = PlanConfig()
        metadata: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "software_version": __version__,
            "data_source": self.workspace.data_source,
            "is_simulation": self.workspace.is_simulation,
            "subject_id": subject_info["subject_id"],
            "block_id": block_id,
            "recording_order": recording_order,
            "collection_type": ct,
            "collection_type_label": COLLECTION_LABELS_ZH.get(ct, ct),
            "collection_dir": COLLECTION_DIR_MAP[ct],
            "support_leg": condition["support_leg"],
            "leg_length_cm": condition["leg_length_cm"],
            "distance_ratio": condition["distance_ratio"],
            "calculated_target_distance_cm": condition["calculated_target_distance_cm"],
            "actual_set_distance_cm": condition["actual_set_distance_cm"],
            "target_distance_cm": condition["target_distance_cm"],
            "target_distance_source": condition["target_distance_source"],
            "expected_trials": req["expected_trials"],
            "completed_trials": 0,
            "plan_reference": {
                "subjects": list(plan.subjects),
                "support_legs": list(plan.support_legs),
                "distance_ratios": list(plan.distance_ratios),
                "blocks_per_condition": plan.blocks_per_condition,
                "trials_per_block": plan.trials_per_block,
                "planned_blocks_per_subject": plan.planned_blocks_per_subject(),
                "planned_trials_per_subject": plan.planned_trials_per_subject(),
                "planned_blocks_total": plan.planned_blocks_total(),
                "planned_trials_total": plan.planned_trials_total(),
            },
            "actual_condition_order": [],
            "subject_snapshot": dict(subject_info),
            "video_settings": video_settings,
            "video_enabled": video_enabled,
            "imu": {
                **imu_settings,
                "configured_rate_hz": imu_settings["configured_rate_hz"],
                "rate_configuration": imu_settings["rate_configuration"],
                "wear_orientation_note": imu_settings["wear_orientation_note"],
                "measured": None,
                "interruption_count": 0,
            },
            "video_dir": video_dir_rel,
            "video_dir_relative_to_block": "video",
            "imu_dir": imu_dir_rel,
            "video_start_confirmed": False,
            "video_stop_confirmed": False,
            "status": "created",
            "operator_note": req["note"],
            "notes": [],
            "technical_anomalies": [],
            "interruptions": [],
            "abort_reason": None,
            "abort_type": None,
            "created": {"monotonic_ns": now_ns, "utc": now_utc},
            "start": None,
            "end": None,
            "workflow": {
                "state": STATE_CREATED,
                "paused": False,
                "current_trial_index": 0,
                "trial_events": {
                    "ready": None,
                    "jump": None,
                    "landing": None,
                    "release": None,
                },
                "rest_start_monotonic_ns": None,
                "resumed_count": 0,
                "min_hold_after_landing_s": DEFAULT_MIN_HOLD_AFTER_LANDING_S,
                "min_rest_s": DEFAULT_MIN_REST_S,
            },
        }
        manifest: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "data_source": self.workspace.data_source,
            "is_simulation": self.workspace.is_simulation,
            "block_id": block_id,
            "recording_order": recording_order,
            "subject_id": subject_info["subject_id"],
            "collection_type": ct,
            "video_dir": "video",  # 相对组根目录的预建空目录
            "video_dir_workspace_relative": video_dir_rel,
            "video_start_confirmed": False,
            "video_stop_confirmed": False,
            "video_enabled": video_enabled,
            "video_settings": video_settings,
            "event_links": {key: None for key in MANIFEST_EVENT_LINK_KEYS},
            "notes": [
                "video/ 为预建空目录，不包含占位文件；不记录或检查实际视频文件名、导入状态或文件存在性。",
                "开始/停止视频提示时间与人工确认时间仅作后续同步参考，不等于视频帧时间戳。",
                *(
                    ["本组设置为未录像（熟悉练习/预实验）：不产生视频/同步提示事件，video/ 保持为空。"]
                    if not video_enabled
                    else []
                ),
            ],
        }

        workflow = BlockWorkflow(
            workbench=self,
            block_dir=block_dir,
            storage=storage,
            metadata=metadata,
            manifest=manifest,
            clock=self.clock,
            session=None,
        )
        workflow._refresh_actual_condition_order()
        storage.save_metadata(metadata)
        storage.save_manifest(manifest)
        return workflow

    # ------------------------------------------------------------------ 打开/恢复
    def open_block(
        self,
        block_ref: str | Path,
        *,
        clock: Any | None = None,
    ) -> BlockWorkflow:
        """打开已有组；若处于采集中则断点续接流程状态与 IMU 文件（明确标记中断）。"""
        if isinstance(block_ref, Path):
            block_dir = block_ref
        elif isinstance(block_ref, str) and Path(block_ref).is_dir():
            block_dir = Path(block_ref)
        else:
            found = self.workspace.find_block_paths(str(block_ref))
            if found is None:
                raise WorkflowError(f"未找到组：{block_ref}")
            block_dir = found[1]

        storage = BlockStorage(block_dir, existing=True)
        metadata = storage.load_metadata()
        manifest = storage.load_manifest()
        block_clock = clock or self.clock
        workflow = BlockWorkflow(
            workbench=self,
            block_dir=block_dir,
            storage=storage,
            metadata=metadata,
            manifest=manifest,
            clock=block_clock,
            session=None,
        )
        status = metadata.get("status")
        if status in ("recording", "created"):
            if status == "recording" and workflow.state not in (STATE_CREATED,):
                self._resume_recording(workflow)
            else:
                workflow._persist()
        else:
            workflow._ended = True
            workflow._close_storage()
        return workflow

    def _resume_recording(self, workflow: BlockWorkflow) -> None:
        imu_meta = workflow.metadata.get("imu") or {}
        start_info = workflow.metadata.get("start") or {}
        resume_note = "程序重启后恢复采集：中断期间数据缺失，不视为连续采集"
        interruption_notes: list[str] = workflow.metadata.setdefault("interruptions", [])
        workflow._resumed_count += 1
        interruption_text = (
            f"{resume_note}（第 {workflow._resumed_count} 次恢复，"
            f"时间 {workflow._now_utc()}）"
        )
        interruption_notes.append(interruption_text)
        workflow.metadata.setdefault("technical_anomalies", []).append(interruption_text)
        workflow.metadata["imu"]["interruption_count"] = len(interruption_notes)

        if workflow.imu_dir.is_dir() and (workflow.imu_dir / "imu_raw.csv").exists():
            try:
                store = CaptureStore.open_existing(workflow.imu_dir)
                resume_state = load_resume_state(
                    workflow.imu_dir,
                    long_gap_threshold_s=1.0,
                )
                session = AcquisitionSession(
                    store,
                    device_info=imu_meta.get("device") or {},
                    configured_rate_hz=imu_meta.get("configured_rate_hz"),
                    rate_configuration=imu_meta.get(
                        "rate_configuration", "unchanged_device_default"
                    ),
                    notes=[
                        "阶段 2 工作台采集（单独组目录）。",
                        *workflow.metadata.get("notes", []),
                    ],
                    clock=workflow.clock,
                    tool_name=DEFAULT_WORKBENCH_TOOL_NAME,
                    mode=imu_meta.get("mode", "real_ble"),
                    data_source=workflow.workspace.data_source,
                    start_monotonic_ns=start_info.get("monotonic_ns"),
                    start_utc=start_info.get("utc"),
                    resume_state=resume_state,
                )
            except Exception as exc:  # noqa: BLE001
                workflow._close_storage()
                raise WorkflowError(f"无法续接组 {workflow.block_id} 的 IMU 文件：{exc}") from exc
            session.record_interruption(
                interruption_text,
                monotonic_ns=workflow._now_ns(),
                utc_time=workflow._now_utc(),
            )
            session.flush()
            workflow.session = session
            workflow._origin_monotonic_ns = int(
                start_info.get("monotonic_ns", workflow._origin_monotonic_ns)
            )

        resumed_event = workflow._log_event(
            "workflow_resumed",
            trial_id=workflow.trial_id or "",
            note=interruption_text,
            event_class="system",
        )
        workflow.metadata.setdefault("event_refs", {})["workflow_resumed"] = _event_ref(
            resumed_event
        )
        # 在全局拍摄顺序清单备注中明确标记技术异常/中断恢复
        rows = workflow.workspace.read_index()
        existing_note = ""
        for row in rows:
            if row.get("block_id") == workflow.block_id:
                existing_note = str(row.get("note") or "")
                break
        marker = f"中断恢复（第{workflow._resumed_count}次）：程序重启导致IMU数据空缺，非连续采集"
        combined = f"{existing_note}；{marker}" if existing_note else marker
        workflow._update_index(note=combined)
        workflow._persist()

    # ------------------------------------------------------------------ 查询/进度
    def list_blocks(
        self,
        *,
        subject_id: str | None = None,
        collection_type: str | None = None,
    ) -> list[dict[str, Any]]:
        rows = self.workspace.read_index()
        result = []
        for row in rows:
            if subject_id and row.get("subject_id") != subject_id:
                continue
            if collection_type and row.get("collection_type") != collection_type:
                continue
            result.append(row)
        return result

    def progress(
        self,
        collection_type: str = "formal",
        subject_id: str | None = None,
        plan_config: PlanConfig | None = None,
    ) -> dict[str, Any]:
        """统计计划值、已完成组次/试次与剩余任务（含实际条件顺序）。"""
        plan = plan_config or PlanConfig(collection_type=collection_type)
        rows = self.list_blocks(collection_type=collection_type)
        if subject_id:
            rows = [r for r in rows if r.get("subject_id") == subject_id]

        if collection_type == "formal":
            ordered_subjects = list(plan.subjects)
            for r in rows:
                sid = str(r.get("subject_id"))
                if sid not in ordered_subjects:
                    ordered_subjects.append(sid)
            if subject_id:
                ordered_subjects = [s for s in ordered_subjects if s == subject_id] or [subject_id]
            planned_per_subject_blocks = plan.planned_blocks_per_subject()
            planned_per_subject_trials = plan.planned_trials_per_subject()
            planned_total_blocks = planned_per_subject_blocks * len(ordered_subjects)
            planned_total_trials = planned_per_subject_trials * len(ordered_subjects)
        else:
            ordered_subjects = sorted({str(r.get("subject_id")) for r in rows})
            planned_per_subject_blocks = None
            planned_per_subject_trials = None
            planned_total_blocks = None
            planned_total_trials = None

        subjects_summary: dict[str, Any] = {}
        total_completed_blocks = 0
        total_completed_trials = 0
        for sid in ordered_subjects:
            subj_rows = [r for r in rows if r.get("subject_id") == sid]
            completed_blocks = sum(1 for r in subj_rows if r.get("status") == "completed")
            completed_trials = sum(
                int(r.get("completed_trials") or 0)
                for r in subj_rows
                if r.get("status") == "completed"
            )
            total_completed_blocks += completed_blocks
            total_completed_trials += completed_trials
            by_condition: dict[str, Any] = {}
            if collection_type == "formal":
                for leg in plan.support_legs:
                    for ratio in plan.distance_ratios:
                        key = f"{leg}_{int(round(ratio * 100))}%"
                        cond_rows = [
                            r
                            for r in subj_rows
                            if r.get("support_leg") == leg
                            and abs(float(r.get("distance_ratio", 0)) - ratio) < 1e-9
                        ]
                        cond_completed_blocks = sum(
                            1 for r in cond_rows if r.get("status") == "completed"
                        )
                        cond_completed_trials = sum(
                            int(r.get("completed_trials") or 0)
                            for r in cond_rows
                            if r.get("status") == "completed"
                        )
                        by_condition[key] = {
                            "support_leg": leg,
                            "distance_ratio": ratio,
                            "planned_blocks": plan.blocks_per_condition,
                            "completed_blocks": cond_completed_blocks,
                            "remaining_blocks": max(0, plan.blocks_per_condition - cond_completed_blocks),
                            "planned_trials": plan.blocks_per_condition * plan.trials_per_block,
                            "completed_trials": cond_completed_trials,
                        }
            actual_order = [
                {
                    "recording_order": r["recording_order"],
                    "block_id": r["block_id"],
                    "collection_type": r["collection_type"],
                    "support_leg": r["support_leg"],
                    "distance_ratio": r["distance_ratio"],
                    "target_distance_cm": r["target_distance_cm"],
                    "status": r["status"],
                    "completed_trials": r.get("completed_trials", 0),
                }
                for r in sorted(subj_rows, key=lambda x: x["recording_order"])
            ]
            subjects_summary[sid] = {
                "planned_blocks": planned_per_subject_blocks,
                "completed_blocks": completed_blocks,
                "remaining_blocks": (
                    max(0, planned_per_subject_blocks - completed_blocks)
                    if planned_per_subject_blocks is not None
                    else None
                ),
                "planned_trials": planned_per_subject_trials,
                "completed_trials": completed_trials,
                "remaining_trials": (
                    max(0, planned_per_subject_trials - completed_trials)
                    if planned_per_subject_trials is not None
                    else None
                ),
                "by_condition": by_condition if by_condition else None,
                "actual_condition_order": actual_order,
                "blocks": [
                    {
                        "block_id": r["block_id"],
                        "recording_order": r["recording_order"],
                        "status": r["status"],
                        "support_leg": r["support_leg"],
                        "distance_ratio": r["distance_ratio"],
                        "target_distance_cm": r["target_distance_cm"],
                        "completed_trials": r.get("completed_trials", 0),
                        "expected_trials": r.get("expected_trials", 0),
                    }
                    for r in sorted(subj_rows, key=lambda x: x["recording_order"])
                ],
            }

        return {
            "schema_version": SCHEMA_VERSION,
            "data_source": self.workspace.data_source,
            "is_simulation": self.workspace.is_simulation,
            "collection_type": collection_type,
            "planned": {
                "subjects": ordered_subjects,
                "support_legs": list(plan.support_legs) if collection_type == "formal" else None,
                "distance_ratios": list(plan.distance_ratios) if collection_type == "formal" else None,
                "blocks_per_condition": plan.blocks_per_condition if collection_type == "formal" else None,
                "trials_per_block": plan.trials_per_block if collection_type == "formal" else None,
                "blocks_total": planned_total_blocks,
                "trials_total": planned_total_trials,
            },
            "completed": {
                "blocks": total_completed_blocks,
                "trials": total_completed_trials,
            },
            "remaining": {
                "blocks": (
                    max(0, planned_total_blocks - total_completed_blocks)
                    if planned_total_blocks is not None
                    else None
                ),
                "trials": (
                    max(0, planned_total_trials - total_completed_trials)
                    if planned_total_trials is not None
                    else None
                ),
            },
            "subjects": subjects_summary,
        }
