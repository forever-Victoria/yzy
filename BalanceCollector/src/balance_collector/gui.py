"""阶段 3：PySide6 中文桌面采集工作台。

面向记录者：大字当前指令、被试/条件录入、真实 BLE IMU 连接/断开与状态显示、
阶段 2 状态机流程、实时原始数值/曲线预览、提示音开关、文件保存与质量提示。
"""

from __future__ import annotations

import io
import math
import os
import sys
import time
import wave
from collections import deque
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer, Slot
from PySide6.QtGui import QColor, QFont, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QSplitter,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .ble_worker import BleWorker
from .clock import SystemClock
from .models import (
    COLLECTION_LABELS_ZH,
    DISTANCE_RATIOS,
    OUTCOME_CODES,
    OUTCOME_LABELS_ZH,
    RATIO_LABELS_ZH,
    BlockRequest,
    ValidationError,
    normalize_subject,
)
from .protocol import MotionSample, MotionStreamParser
from .simulator import encode_motion_frame
from .workflow import (
    STATE_AWAITING_SYNC_END,
    STATE_AWAITING_SYNC_START,
    STATE_AWAITING_VIDEO_START,
    STATE_AWAITING_VIDEO_STOP,
    STATE_COMPLETED,
    STATE_CREATED,
    STATE_TRIAL_JUMPING,
    STATE_TRIAL_READY,
    STATE_TRIAL_RELEASE_PROMPTED,
    STATE_TRIAL_REST,
    BlockWorkflow,
    Workbench,
    WorkflowError,
)
from .workspace import Workspace

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_ROOT / "data"
SIMULATION_DIR = DATA_DIR / "simulation"

try:  # Windows 提示音；非 Windows 环境下静默跳过
    import winsound  # type: ignore
except Exception:  # pragma: no cover
    winsound = None  # type: ignore


# --------------------------------------------------------------------- 提示音
def _build_tone_wav(segments: list[tuple[float, int]], volume: float) -> bytes:
    """生成内存 WAV 提示音（segments: [(频率Hz, 毫秒), ...]；频率 0 表示静音）。"""
    rate = 44100
    frames = bytearray()
    amp = max(0.0, min(1.0, volume)) * 0.5
    for freq, ms in segments:
        n = int(rate * ms / 1000.0)
        for i in range(n):
            if freq <= 0 or amp <= 0:
                value = 0
            else:
                fade = min(1.0, i / (0.01 * rate), (n - i) / (0.01 * rate))
                value = int(32767 * amp * fade * math.sin(2.0 * math.pi * freq * i / rate))
            frames.extend(int(value).to_bytes(2, "little", signed=True))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(bytes(frames))
    return buf.getvalue()


SOUND_PATTERNS: dict[str, list[tuple[float, int]]] = {
    "video_start": [(880.0, 160), (0.0, 70), (880.0, 160)],
    "video_stop": [(440.0, 200), (0.0, 70), (440.0, 200)],
    "trial": [(660.0, 120)],
    "jump": [(990.0, 150)],
    "release": [(520.0, 150)],
}


class SoundPlayer:
    def __init__(self) -> None:
        self._cache: dict[tuple[str, int], bytes] = {}
        self._keepalive: bytes | None = None

    def play(self, kind: str, volume_percent: int, enabled: bool = True) -> bool:
        if not enabled or volume_percent <= 0 or winsound is None:
            return False
        segs = SOUND_PATTERNS.get(kind)
        if not segs:
            return False
        vol = max(0, min(100, int(volume_percent)))
        key = (kind, vol)
        data = self._cache.get(key)
        if data is None:
            data = _build_tone_wav(segs, vol / 100.0)
            self._cache[key] = data
        self._keepalive = data
        try:
            winsound.PlaySound(
                data,
                winsound.SND_MEMORY | winsound.SND_ASYNC | winsound.SND_NODEFAULT,
            )
            return True
        except Exception:
            return False


# --------------------------------------------------------------------- 实时曲线控件
class RealtimePlotWidget(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._values: list[float] = []
        self._title = ""
        self._unit = ""
        self._color = QColor("#2563eb")
        self.setMinimumHeight(180)
        from PySide6.QtWidgets import QSizePolicy

        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_trace(
        self,
        values: list[float],
        *,
        title: str,
        unit: str,
        color: str = "#2563eb",
    ) -> None:
        self._values = values
        self._title = title
        self._unit = unit
        self._color = QColor(color)
        self.update()

    def paintEvent(self, event: Any) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = self.rect().adjusted(1, 1, -1, -1)
        painter.fillRect(rect, QColor("#ffffff"))
        painter.setPen(QPen(QColor("#cbd5e1"), 1))
        painter.drawRect(rect)
        left, right, top, bottom = 48, 10, 24, 20
        plot = rect.adjusted(left, top, -right, -bottom)

        painter.setPen(QColor("#334155"))
        painter.setFont(QFont("Microsoft YaHei UI", 9))
        painter.drawText(8, 16, f"{self._title}")
        if len(self._values) < 2:
            painter.setPen(QColor("#94a3b8"))
            painter.drawText(plot, Qt.AlignmentFlag.AlignCenter, "暂无实时数据（原始预览）")
            painter.end()
            return

        vmin = min(self._values)
        vmax = max(self._values)
        if abs(vmax - vmin) < 1e-9:
            vmax = vmin + 1.0
        pad = (vmax - vmin) * 0.12
        lo, hi = vmin - pad, vmax + pad
        span = hi - lo

        # 网格与刻度
        painter.setPen(QPen(QColor("#e2e8f0"), 1))
        for i in range(1, 4):
            y = int(plot.top() + plot.height() * i / 4)
            painter.drawLine(plot.left(), y, plot.right(), y)
        painter.setPen(QColor("#64748b"))
        painter.setFont(QFont("Consolas", 8))
        painter.drawText(2, plot.top() + 8, f"{hi:.2f}")
        painter.drawText(2, plot.bottom(), f"{lo:.2f}")

        n = len(self._values)
        pts = []
        for i, val in enumerate(self._values):
            x = plot.left() + plot.width() * i / max(1, n - 1)
            y = plot.bottom() - plot.height() * (val - lo) / span
            pts.append((int(x), int(y)))
        pen = QPen(self._color, 2)
        painter.setPen(pen)
        for i in range(1, len(pts)):
            painter.drawLine(pts[i - 1][0], pts[i - 1][1], pts[i][0], pts[i][1])
        painter.setPen(QColor("#475569"))
        painter.drawText(
            plot.right() - 150, rect.bottom() - 4, f"当前 {self._values[-1]:+.3f} {self._unit}"
        )
        painter.end()


# --------------------------------------------------------------------- 主窗口
class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("BalanceCollector 实验采集工作台")
        self.resize(1560, 960)

        self.clock = SystemClock()
        self.real_workspace = Workspace(DATA_DIR, data_source="real_device")
        self.sim_workspace = Workspace(SIMULATION_DIR, data_source="simulated")
        self.workbenches = {
            "real": Workbench(self.real_workspace, self.clock),
            "sim": Workbench(self.sim_workspace, self.clock),
        }
        self.mode = "real"
        self.workflow: BlockWorkflow | None = None

        # BLE 后台线程
        self.ble = BleWorker()
        self.ble.devices_ready.connect(self._on_devices_ready)
        self.ble.scan_failed.connect(self._on_scan_failed)
        self.ble.connected.connect(self._on_ble_connected)
        self.ble.connect_failed.connect(self._on_connect_failed)
        self.ble.disconnected.connect(self._on_ble_disconnected)
        self.ble.notification.connect(self._handle_notification_bytes)

        self.ble_connected = False
        self.ble_connecting = False
        self.ble_scanning = False
        self.ble_info: dict[str, Any] | None = None
        self._ble_interrupted_active = False

        # 预览解析与统计（降频显示，不影响原始记录）
        self.preview_parser = MotionStreamParser()
        self.preview_notif_id = 0
        self.preview_sample_count = 0
        self.preview_notification_count = 0
        self.preview_anomaly_count = 0
        self.preview_latest_sample: MotionSample | None = None
        self.preview_latest_ns: int | None = None
        self.preview_notif_times: deque[int] = deque(maxlen=50)
        self.preview_notif_frames: deque[int] = deque(maxlen=50)
        self.history: dict[str, deque[float]] = {
            key: deque(maxlen=300)
            for key in (
                "az_g",
                "acc_norm",
                "wx_deg_s",
                "wy_deg_s",
                "wz_deg_s",
                "roll_deg",
                "pitch_deg",
                "yaw_deg",
            )
        }

        self._file_error: str | None = None
        self._last_flush_text = "—"
        self._tick_counter = 0
        self._switching_mode = False
        self._sim_counter = 0

        self.sound = SoundPlayer()
        self._build_ui()
        self._connect_signals()

        # 模拟数据源定时器（仅在模拟模式运行）
        self.sim_timer = QTimer(self)
        self.sim_timer.setInterval(40)
        self.sim_timer.timeout.connect(self._sim_tick)

        self.ui_timer = QTimer(self)
        self.ui_timer.setInterval(100)
        self.ui_timer.timeout.connect(self._tick_ui)
        self.ui_timer.start()

        self.flush_timer = QTimer(self)
        self.flush_timer.setInterval(1000)
        self.flush_timer.timeout.connect(self._flush_tick)
        self.flush_timer.start()

        self._apply_mode_ui()
        self._on_collection_changed()
        self._refresh_ui()

    # ------------------------------------------------------------------ UI 构建
    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(8, 6, 8, 6)
        root.setSpacing(6)

        # ---------- 顶部状态栏 ----------
        header = QFrame()
        header.setStyleSheet(
            "QFrame{background:#f1f5f9;border:1px solid #cbd5e1;border-radius:8px;}"
        )
        hl = QHBoxLayout(header)
        hl.setContentsMargins(10, 6, 10, 6)
        hl.setSpacing(12)
        self.mode_badge = QLabel("真实采集")
        self.mode_badge.setFont(QFont("Microsoft YaHei UI", 11, QFont.Weight.Bold))
        self.mode_badge.setStyleSheet(
            "color:white;background:#0f766e;padding:4px 10px;border-radius:6px;"
        )
        hl.addWidget(self.mode_badge)

        self.lbl_conn_header = QLabel("IMU 未连接")
        self.lbl_conn_header.setFont(QFont("Microsoft YaHei UI", 10, QFont.Weight.Bold))
        hl.addWidget(self.lbl_conn_header)

        self.lbl_stats_samples = QLabel("实时样本 0")
        self.lbl_stats_rate = QLabel("实测速率 —")
        self.lbl_stats_duration = QLabel("本组时长 0.0 s")
        self.lbl_stats_save = QLabel("文件：未开始")
        for w in (
            self.lbl_stats_samples,
            self.lbl_stats_rate,
            self.lbl_stats_duration,
            self.lbl_stats_save,
        ):
            w.setFont(QFont("Microsoft YaHei UI", 10))
            hl.addWidget(w)
        hl.addStretch(1)

        hl.addWidget(QLabel("大字字号"))
        self.font_size_spin = QSpinBox()
        self.font_size_spin.setRange(24, 72)
        self.font_size_spin.setValue(42)
        self.font_size_spin.setSuffix(" pt")
        self.font_size_spin.setFixedWidth(90)
        hl.addWidget(self.font_size_spin)

        self.btn_fullscreen = QPushButton("全屏 (F11)")
        self.btn_fullscreen.setMinimumHeight(32)
        hl.addWidget(self.btn_fullscreen)
        root.addWidget(header)

        # ---------- 主体三栏 ----------
        splitter = QSplitter(Qt.Orientation.Horizontal)
        root.addWidget(splitter, 1)

        # ---- 左栏：连接、被试、条件 ----
        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        left_widget = QWidget()
        left_scroll.setWidget(left_widget)
        left_layout = QVBoxLayout(left_widget)
        left_layout.setContentsMargins(4, 4, 4, 4)
        left_layout.setSpacing(8)
        splitter.addWidget(left_scroll)

        # 模式切换
        mode_box = QGroupBox("运行模式")
        mode_layout = QVBoxLayout(mode_box)
        mode_row = QHBoxLayout()
        self.radio_real = QRadioButton("真实 IMU 采集")
        self.radio_sim = QRadioButton("模拟模式（演示，SIMULATED）")
        self.radio_real.setChecked(True)
        self.mode_group = QButtonGroup(self)
        self.mode_group.addButton(self.radio_real)
        self.mode_group.addButton(self.radio_sim)
        mode_row.addWidget(self.radio_real)
        mode_row.addWidget(self.radio_sim)
        mode_layout.addLayout(mode_row)
        self.lbl_mode_note = QLabel(
            "模拟模式只写入 data/simulation/，不会进入正式/预实验真实数据目录。"
        )
        self.lbl_mode_note.setWordWrap(True)
        self.lbl_mode_note.setStyleSheet("color:#64748b;font-size:9pt;")
        mode_layout.addWidget(self.lbl_mode_note)
        left_layout.addWidget(mode_box)

        # IMU 连接
        conn_box = QGroupBox("IMU 连接（WT9011DCL-BT50 / BLE）")
        conn_layout = QVBoxLayout(conn_box)
        row_scan = QHBoxLayout()
        self.device_combo = QComboBox()
        self.device_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.device_combo.setMinimumContentsLength(22)
        self.btn_scan = QPushButton("扫描设备")
        row_scan.addWidget(self.device_combo, 1)
        row_scan.addWidget(self.btn_scan)
        conn_layout.addLayout(row_scan)

        row_conn = QHBoxLayout()
        self.btn_connect = QPushButton("连接 IMU")
        self.btn_connect.setStyleSheet(
            "QPushButton{background:#2563eb;color:white;font-weight:bold;padding:7px 14px;border-radius:5px;}"
            "QPushButton:disabled{background:#94a3b8;}"
        )
        self.rate_set_combo = QComboBox()
        self.rate_set_combo.addItem("连接时不修改设备配置", None)
        self.rate_set_combo.addItem("连接时设置 10 Hz", 10)
        self.rate_set_combo.addItem("连接时设置 50 Hz", 50)
        self.rate_set_combo.addItem("连接时设置 100 Hz", 100)
        row_conn.addWidget(self.btn_connect)
        row_conn.addWidget(self.rate_set_combo, 1)
        conn_layout.addLayout(row_conn)

        adv_row = QHBoxLayout()
        self.notify_uuid_edit = QLineEdit()
        self.notify_uuid_edit.setPlaceholderText("notify UUID（可选，多候选时填）")
        self.write_uuid_edit = QLineEdit()
        self.write_uuid_edit.setPlaceholderText("write UUID（可选，多候选时填）")
        adv_row.addWidget(self.notify_uuid_edit)
        adv_row.addWidget(self.write_uuid_edit)
        conn_layout.addLayout(adv_row)

        self.lbl_conn_detail = QLabel("未连接。点击“扫描设备”后选择设备再连接（不按名称自动连接）。")
        self.lbl_conn_detail.setWordWrap(True)
        self.lbl_conn_detail.setStyleSheet("color:#475569;font-size:9pt;")
        conn_layout.addWidget(self.lbl_conn_detail)
        left_layout.addWidget(conn_box)

        # 被试信息
        subj_box = QGroupBox("被试信息（匿名编号，不填姓名）")
        subj_form = QFormLayout(subj_box)
        self.subject_id_combo = QComboBox()
        self.subject_id_combo.setEditable(True)
        self.subject_id_combo.addItems(["S01", "S02", "S03", "S04"])
        subj_form.addRow("被试编号", self.subject_id_combo)

        self.height_spin = QDoubleSpinBox()
        self.height_spin.setRange(100.0, 250.0)
        self.height_spin.setDecimals(1)
        self.height_spin.setValue(170.0)
        self.height_spin.setSuffix(" cm")
        subj_form.addRow("身高", self.height_spin)

        self.left_leg_spin = QDoubleSpinBox()
        self.left_leg_spin.setRange(40.0, 150.0)
        self.left_leg_spin.setDecimals(1)
        self.left_leg_spin.setValue(80.0)
        self.left_leg_spin.setSuffix(" cm")
        subj_form.addRow("左腿长", self.left_leg_spin)

        self.right_leg_spin = QDoubleSpinBox()
        self.right_leg_spin.setRange(40.0, 150.0)
        self.right_leg_spin.setDecimals(1)
        self.right_leg_spin.setValue(80.0)
        self.right_leg_spin.setSuffix(" cm")
        subj_form.addRow("右腿长", self.right_leg_spin)

        self.dominant_combo = QComboBox()
        self.dominant_combo.addItem("未知", "unknown")
        self.dominant_combo.addItem("左腿", "left")
        self.dominant_combo.addItem("右腿", "right")
        subj_form.addRow("惯用腿", self.dominant_combo)

        self.footwear_edit = QLineEdit()
        self.footwear_edit.setPlaceholderText("可选，如：同款运动鞋")
        subj_form.addRow("鞋具", self.footwear_edit)

        self.subject_notes_edit = QLineEdit()
        self.subject_notes_edit.setPlaceholderText("可选")
        subj_form.addRow("被试备注", self.subject_notes_edit)

        self.btn_save_subject = QPushButton("保存 / 更新被试信息")
        subj_form.addRow(self.btn_save_subject)
        left_layout.addWidget(subj_box)

        # 实验条件
        cond_box = QGroupBox("实验条件与视频设置")
        cond_form = QFormLayout(cond_box)
        self.collection_combo = QComboBox()
        self.collection_combo.addItem("预实验（pilot）", "pilot")
        self.collection_combo.addItem("熟悉练习（familiar）", "familiar")
        self.collection_combo.addItem("正式实验（formal）", "formal")
        cond_form.addRow("采集类型", self.collection_combo)

        self.support_leg_combo = QComboBox()
        self.support_leg_combo.addItem("左腿（L，同腿起跳落地）", "L")
        self.support_leg_combo.addItem("右腿（R，同腿起跳落地）", "R")
        cond_form.addRow("起跳/落地腿", self.support_leg_combo)

        self.ratio_combo = QComboBox()
        for ratio in DISTANCE_RATIOS:
            self.ratio_combo.addItem(RATIO_LABELS_ZH[ratio], ratio)
        cond_form.addRow("距离比例", self.ratio_combo)

        self.lbl_calc_target = QLabel("计算目标距离：—")
        self.lbl_calc_target.setStyleSheet("font-weight:bold;color:#0f766e;")
        cond_form.addRow("目标距离", self.lbl_calc_target)

        self.actual_set_edit = QLineEdit()
        self.actual_set_edit.setPlaceholderText("可选：实际地面布置距离 cm（留空=用计算值）")
        cond_form.addRow("实设距离", self.actual_set_edit)

        self.expected_trials_spin = QSpinBox()
        self.expected_trials_spin.setRange(1, 50)
        self.expected_trials_spin.setValue(5)
        cond_form.addRow("本组预期次数", self.expected_trials_spin)

        self.record_video_check = QCheckBox(
            "本组录制视频（正式实验必须；熟悉练习/预实验可不录像，只采 IMU）"
        )
        self.record_video_check.setChecked(True)
        self.record_video_check.setToolTip(
            "不勾选（仅熟悉练习/预实验允许）：跳过开始/停止录像与同步动作提示，"
            "不写入视频确认事件，数据与索引明确标记“未录像”，video/ 保持为空。"
        )
        cond_form.addRow("录像", self.record_video_check)

        self.video_device_edit = QLineEdit()
        self.video_device_edit.setPlaceholderText("可选，如：手机 A")
        cond_form.addRow("视频设备", self.video_device_edit)
        self.video_res_edit = QLineEdit()
        self.video_res_edit.setPlaceholderText("可选，如：1920x1080")
        cond_form.addRow("视频分辨率", self.video_res_edit)
        self.video_fps_edit = QLineEdit()
        self.video_fps_edit.setPlaceholderText("可选，标称帧率，如：60")
        cond_form.addRow("标称帧率", self.video_fps_edit)
        self.wear_note_edit = QLineEdit("后腰正中，佩戴方向一致")
        cond_form.addRow("IMU 佩戴备注", self.wear_note_edit)
        self.block_note_edit = QLineEdit()
        self.block_note_edit.setPlaceholderText("可选：本组备注")
        cond_form.addRow("本组初始备注", self.block_note_edit)

        self.btn_create_block = QPushButton("创建新组（先建 imu/ 再建空 video/）")
        self.btn_create_block.setMinimumHeight(40)
        self.btn_create_block.setStyleSheet(
            "QPushButton{background:#0f766e;color:white;font-weight:bold;border-radius:5px;padding:8px;}"
            "QPushButton:disabled{background:#94a3b8;}"
        )
        cond_form.addRow(self.btn_create_block)
        left_layout.addWidget(cond_box)
        left_layout.addStretch(1)

        # ---- 中栏：大字提示 + 本次情况 + 操作按钮 ----
        center_widget = QWidget()
        center_layout = QVBoxLayout(center_widget)
        center_layout.setContentsMargins(6, 4, 6, 4)
        center_layout.setSpacing(8)
        splitter.addWidget(center_widget)

        self.lbl_block_title = QLabel("尚未创建本组")
        self.lbl_block_title.setFont(QFont("Microsoft YaHei UI", 12, QFont.Weight.Bold))
        self.lbl_block_title.setStyleSheet("color:#0f172a;")
        self.lbl_block_title.setWordWrap(True)
        center_layout.addWidget(self.lbl_block_title)

        self.lbl_prompt = QLabel("请先在左侧连接 IMU 并创建新组")
        self.lbl_prompt.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_prompt.setWordWrap(True)
        self.lbl_prompt.setMinimumHeight(190)
        from PySide6.QtWidgets import QSizePolicy

        self.lbl_prompt.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Expanding,
        )
        self._apply_prompt_font(42)
        center_layout.addWidget(self.lbl_prompt, 3)

        self.lbl_hint = QLabel("")
        self.lbl_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_hint.setWordWrap(True)
        self.lbl_hint.setStyleSheet(
            "color:#92400e;background:#fef3c7;border-radius:5px;padding:5px;font-size:10pt;"
        )
        center_layout.addWidget(self.lbl_hint)

        # 本次情况
        outcome_box = QGroupBox("本次情况（可多选；不勾选=未填；‘未知’与未填分开保留）")
        outcome_layout = QVBoxLayout(outcome_box)
        grid = QGridLayout()
        self.outcome_checks: dict[str, QCheckBox] = {}
        for i, code in enumerate(OUTCOME_CODES):
            cb = QCheckBox(OUTCOME_LABELS_ZH.get(code, code))
            self.outcome_checks[code] = cb
            grid.addWidget(cb, i // 4, i % 4)
        outcome_layout.addLayout(grid)
        note_row = QHBoxLayout()
        self.trial_note_edit = QLineEdit()
        self.trial_note_edit.setPlaceholderText("本次记录者备注（可选）")
        note_row.addWidget(QLabel("本次备注："))
        note_row.addWidget(self.trial_note_edit, 1)
        outcome_layout.addLayout(note_row)
        center_layout.addWidget(outcome_box)

        # 分组按钮
        video_box = QGroupBox("视频与同步流程")
        vg = QGridLayout(video_box)
        self.btn_start = self._action_button("开始采集本组（提示：请开始录制视频）", "primary")
        self.btn_video_started = self._action_button("视频已开始", "primary")
        self.btn_sync_start_done = self._action_button("开始同步动作已完成", "normal")
        self.btn_sync_end_done = self._action_button("结束同步动作已完成", "normal")
        self.btn_video_stopped = self._action_button("视频已停止（结束本组并保存 IMU）", "success")
        vg.addWidget(self.btn_start, 0, 0)
        vg.addWidget(self.btn_video_started, 0, 1)
        vg.addWidget(self.btn_sync_start_done, 0, 2)
        vg.addWidget(self.btn_sync_end_done, 1, 0)
        vg.addWidget(self.btn_video_stopped, 1, 1, 1, 2)
        center_layout.addWidget(video_box)

        trial_box = QGroupBox("试次流程")
        tg = QGridLayout(trial_box)
        self.btn_ready = self._action_button("已准备好（提示：请向前跳跃）", "primary")
        self.btn_landing = self._action_button("确认落地（粗略标记，可选）", "normal")
        self.btn_release = self._action_button("可以放脚，休息", "primary")
        self.btn_force_release = self._action_button("强制放行（异常/安全）", "warn")
        self.btn_trial_end = self._action_button("结束本次并保存情况", "success")
        self.btn_next_trial = self._action_button("下一次动作（第 n 次请准备）", "primary")
        tg.addWidget(self.btn_ready, 0, 0)
        tg.addWidget(self.btn_landing, 0, 1)
        tg.addWidget(self.btn_release, 0, 2)
        tg.addWidget(self.btn_force_release, 1, 0)
        tg.addWidget(self.btn_trial_end, 1, 1)
        tg.addWidget(self.btn_next_trial, 1, 2)
        center_layout.addWidget(trial_box)

        ctrl_row = QHBoxLayout()
        self.btn_pause = self._action_button("暂停流程", "normal")
        self.btn_abort = self._action_button("中止本组", "warn")
        self.btn_emergency = self._action_button("紧急中止（安全优先）", "danger")
        ctrl_row.addWidget(self.btn_pause)
        ctrl_row.addWidget(self.btn_abort)
        ctrl_row.addWidget(self.btn_emergency)
        center_layout.addLayout(ctrl_row)

        # ---- 右栏：实时数值、曲线、备注、路径 ----
        right_scroll = QScrollArea()
        right_scroll.setWidgetResizable(True)
        right_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        right_widget = QWidget()
        right_scroll.setWidget(right_widget)
        right_layout = QVBoxLayout(right_widget)
        right_layout.setContentsMargins(4, 4, 4, 4)
        right_layout.setSpacing(8)
        splitter.addWidget(right_scroll)

        imu_box = QGroupBox("IMU 最近数值（原始）")
        imu_layout = QVBoxLayout(imu_box)
        self.lbl_imu_acc = QLabel("加速度(g)：—")
        self.lbl_imu_gyro = QLabel("角速度(°/s)：—")
        self.lbl_imu_angle = QLabel("角度(°)：—")
        self.lbl_imu_norm = QLabel("|a| = — g    最后接收：—")
        for w in (
            self.lbl_imu_acc,
            self.lbl_imu_gyro,
            self.lbl_imu_angle,
            self.lbl_imu_norm,
        ):
            w.setFont(QFont("Consolas", 10))
            w.setWordWrap(True)
            imu_layout.addWidget(w)
        self.imu_box = imu_box
        right_layout.addWidget(imu_box)

        plot_box = QGroupBox("实时曲线（原始数据预览，不做信号分析）")
        plot_layout = QVBoxLayout(plot_box)
        self.plot_channel_combo = QComboBox()
        self.plot_channel_combo.addItem("加速度 Z (g)", "az_g")
        self.plot_channel_combo.addItem("加速度模长 |a| (g)", "acc_norm")
        self.plot_channel_combo.addItem("角速度 X (°/s)", "wx_deg_s")
        self.plot_channel_combo.addItem("角速度 Y (°/s)", "wy_deg_s")
        self.plot_channel_combo.addItem("角速度 Z (°/s)", "wz_deg_s")
        self.plot_channel_combo.addItem("Roll (°)", "roll_deg")
        self.plot_channel_combo.addItem("Pitch (°)", "pitch_deg")
        self.plot_channel_combo.addItem("Yaw (°)", "yaw_deg")
        plot_layout.addWidget(self.plot_channel_combo)
        self.plot_widget = RealtimePlotWidget()
        plot_layout.addWidget(self.plot_widget)
        right_layout.addWidget(plot_box)

        sound_box = QGroupBox("提示音（仅辅助，不是硬件精确同步）")
        sound_layout = QHBoxLayout(sound_box)
        self.sound_check = QCheckBox("开启提示音")
        self.sound_check.setChecked(True)
        self.sound_slider = QSlider(Qt.Orientation.Horizontal)
        self.sound_slider.setRange(0, 100)
        self.sound_slider.setValue(60)
        self.lbl_sound_volume = QLabel("60%")
        sound_layout.addWidget(self.sound_check)
        sound_layout.addWidget(self.sound_slider, 1)
        sound_layout.addWidget(self.lbl_sound_volume)
        right_layout.addWidget(sound_box)

        info_box = QGroupBox("本组信息、保存路径与实验备注")
        info_layout = QVBoxLayout(info_box)
        self.lbl_recording_order = QLabel("拍摄顺序号：#—")
        self.lbl_recording_order.setStyleSheet("font-weight:bold;color:#0f766e;")
        self.lbl_imu_path = QLabel("IMU 保存目录：—")
        self.lbl_video_path = QLabel("空视频目录：—")
        for w in (self.lbl_imu_path, self.lbl_video_path):
            w.setWordWrap(True)
            w.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        info_layout.addWidget(self.lbl_recording_order)
        info_layout.addWidget(self.lbl_imu_path)
        info_layout.addWidget(self.lbl_video_path)
        self.btn_open_dir = QPushButton("打开本组目录")
        info_layout.addWidget(self.btn_open_dir)
        info_layout.addWidget(QLabel("本组实验备注："))
        self.experiment_note_edit = QTextEdit()
        self.experiment_note_edit.setPlaceholderText("记录本组现场情况、异常、重拍说明等")
        self.experiment_note_edit.setFixedHeight(76)
        info_layout.addWidget(self.experiment_note_edit)
        self.btn_save_note = QPushButton("保存备注到本组 metadata")
        info_layout.addWidget(self.btn_save_note)
        self.lbl_note_status = QLabel("")
        self.lbl_note_status.setStyleSheet("color:#475569;font-size:9pt;")
        info_layout.addWidget(self.lbl_note_status)
        right_layout.addWidget(info_box)
        right_layout.addStretch(1)

        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setStretchFactor(2, 0)
        splitter.setSizes([380, 760, 400])

        # 快捷键
        self._shortcut_f11 = QShortcut(QKeySequence("F11"), self)
        self._shortcut_f11.activated.connect(self._toggle_fullscreen)
        self._shortcut_esc = QShortcut(QKeySequence("Escape"), self)
        self._shortcut_esc.activated.connect(self._exit_fullscreen)

    def _action_button(self, text: str, style: str) -> QPushButton:
        btn = QPushButton(text)
        btn.setMinimumHeight(42)
        btn.setFont(QFont("Microsoft YaHei UI", 10, QFont.Weight.Bold))
        base = (
            "QPushButton{border-radius:5px;padding:7px 8px;%s}"
            "QPushButton:disabled{background:#e2e8f0;color:#94a3b8;border:1px solid #cbd5e1;}"
        )
        if style == "primary":
            css = base % "background:#1d4ed8;color:white;border:1px solid #1e40af;"
        elif style == "success":
            css = base % "background:#15803d;color:white;border:1px solid #166534;"
        elif style == "warn":
            css = base % "background:#b45309;color:white;border:1px solid #92400e;"
        elif style == "danger":
            css = base % "background:#b91c1c;color:white;border:1px solid #991b1b;"
        else:
            css = base % "background:#f8fafc;color:#0f172a;border:1px solid #64748b;"
        btn.setStyleSheet(css)
        return btn

    def _apply_prompt_font(self, size: int) -> None:
        self.lbl_prompt.setStyleSheet(
            f"QLabel{{background:#0f172a;color:#f8fafc;border-radius:12px;"
            f"font-size:{size}pt;font-weight:bold;padding:18px;}}"
        )

    # ------------------------------------------------------------------ 信号连接
    def _connect_signals(self) -> None:
        self.radio_real.toggled.connect(self._on_mode_radio_changed)
        self.radio_sim.toggled.connect(self._on_mode_radio_changed)
        self.btn_scan.clicked.connect(self._on_scan_clicked)
        self.btn_connect.clicked.connect(self._on_connect_clicked)
        self.btn_save_subject.clicked.connect(self._on_save_subject)
        self.btn_create_block.clicked.connect(self._on_create_block)
        self.btn_start.clicked.connect(self._on_start_block)
        self.btn_video_started.clicked.connect(self._on_video_started)
        self.btn_sync_start_done.clicked.connect(self._on_sync_start_done)
        self.btn_ready.clicked.connect(self._on_ready)
        self.btn_landing.clicked.connect(self._on_mark_landing)
        self.btn_release.clicked.connect(self._on_release)
        self.btn_force_release.clicked.connect(self._on_force_release)
        self.btn_trial_end.clicked.connect(self._on_trial_end)
        self.btn_next_trial.clicked.connect(self._on_next_trial)
        self.btn_sync_end_done.clicked.connect(self._on_sync_end_done)
        self.btn_video_stopped.clicked.connect(self._on_video_stopped)
        self.btn_pause.clicked.connect(self._on_pause_toggle)
        self.btn_abort.clicked.connect(self._on_abort)
        self.btn_emergency.clicked.connect(self._on_emergency)
        self.btn_open_dir.clicked.connect(self._on_open_block_dir)
        self.btn_save_note.clicked.connect(self._on_save_note)
        self.btn_fullscreen.clicked.connect(self._toggle_fullscreen)
        self.font_size_spin.valueChanged.connect(self._apply_prompt_font)
        self.collection_combo.currentIndexChanged.connect(self._on_collection_changed)
        self.support_leg_combo.currentIndexChanged.connect(self._update_target_preview)
        self.ratio_combo.currentIndexChanged.connect(self._update_target_preview)
        self.left_leg_spin.valueChanged.connect(self._update_target_preview)
        self.right_leg_spin.valueChanged.connect(self._update_target_preview)
        self.sound_slider.valueChanged.connect(
            lambda v: self.lbl_sound_volume.setText(f"{v}%")
        )

    # ------------------------------------------------------------------ 通用辅助
    @property
    def wb(self) -> Workbench:
        return self.workbenches[self.mode]

    @property
    def is_sim(self) -> bool:
        return self.mode == "sim"

    def _play_sound(self, kind: str) -> None:
        self.sound.play(kind, self.sound_slider.value(), self.sound_check.isChecked())

    def _show_error(self, title: str, message: str) -> None:
        QMessageBox.warning(self, title, message)

    def _collect_subject(self) -> dict[str, Any]:
        return {
            "subject_id": self.subject_id_combo.currentText().strip(),
            "height_cm": self.height_spin.value(),
            "left_leg_cm": self.left_leg_spin.value(),
            "right_leg_cm": self.right_leg_spin.value(),
            "dominant_leg": self.dominant_combo.currentData(),
            "footwear": self.footwear_edit.text(),
            "notes": self.subject_notes_edit.text(),
        }

    def _on_collection_changed(self) -> None:
        if not hasattr(self, "record_video_check"):
            return
        is_formal = self.collection_combo.currentData() == "formal"
        if is_formal:
            self.record_video_check.setChecked(True)
            self.record_video_check.setEnabled(False)
            self.record_video_check.setText(
                "本组录制视频（正式实验必须录像；不可取消）"
            )
        else:
            self.record_video_check.setEnabled(True)
            self.record_video_check.setText(
                "本组录制视频（熟悉练习/预实验可不勾选：不录像，只采 IMU 练习数据）"
            )

    def _update_target_preview(self) -> None:
        leg = self.support_leg_combo.currentData()
        ratio = float(self.ratio_combo.currentData())
        leg_len = self.left_leg_spin.value() if leg == "L" else self.right_leg_spin.value()
        calc = round(leg_len * ratio, 2)
        leg_label = "左腿" if leg == "L" else "右腿"
        self.lbl_calc_target.setText(
            f"{calc:.2f} cm（{leg_label}腿长 {leg_len:.1f} × {RATIO_LABELS_ZH[ratio]}）"
        )

    # ------------------------------------------------------------------ 模式切换
    def _on_mode_radio_changed(self, checked: bool) -> None:
        if self._switching_mode or not checked:
            return
        target = "sim" if self.radio_sim.isChecked() else "real"
        if target == self.mode:
            return
        if self.workflow is not None and not self.workflow.ended:
            QMessageBox.warning(self, "无法切换模式", "当前有未结束的组，请先完成、中止或紧急中止本组。")
            self._revert_mode_radio()
            return
        if self.ble_connected or self.ble_connecting:
            QMessageBox.warning(self, "无法切换模式", "请先在真实模式中点击“断开 IMU”后再切换模式。")
            self._revert_mode_radio()
            return
        self.mode = target
        if self.workflow is not None and self.workflow.ended:
            self._close_workflow_ref()
            self.workflow = None
        self._reset_preview()
        self._apply_mode_ui()
        self._refresh_ui()

    def _revert_mode_radio(self) -> None:
        self._switching_mode = True
        try:
            if self.mode == "real":
                self.radio_real.setChecked(True)
            else:
                self.radio_sim.setChecked(True)
        finally:
            self._switching_mode = False

    def _apply_mode_ui(self) -> None:
        sim = self.is_sim
        if sim:
            self.mode_badge.setText("模拟模式 SIMULATED（仅写入 data/simulation，非真实数据）")
            self.mode_badge.setStyleSheet(
                "color:#7c2d12;background:#fed7aa;padding:4px 10px;border-radius:6px;"
                "border:2px solid #c2410c;"
            )
            if not self.sim_timer.isActive():
                self.sim_timer.start()
            self.btn_scan.setEnabled(False)
            self.btn_connect.setEnabled(False)
            self.device_combo.setEnabled(False)
            self.rate_set_combo.setEnabled(False)
            self.notify_uuid_edit.setEnabled(False)
            self.write_uuid_edit.setEnabled(False)
            self.lbl_conn_detail.setText(
                "模拟模式：内部合成 100 Hz、每通知 4 帧的模拟 IMU 数据（标记 simulated），"
                "不需要真实设备；不代表真实传感器或实验结果。"
            )
            self.lbl_stats_save.setStyleSheet("color:#c2410c;font-weight:bold;")
        else:
            self.mode_badge.setText("真实 IMU 采集")
            self.mode_badge.setStyleSheet(
                "color:white;background:#0f766e;padding:4px 10px;border-radius:6px;"
            )
            if self.sim_timer.isActive():
                self.sim_timer.stop()
            self.btn_scan.setEnabled(not self.ble_scanning)
            self.btn_connect.setEnabled(not self.ble_connecting)
            self.device_combo.setEnabled(True)
            self.rate_set_combo.setEnabled(True)
            self.notify_uuid_edit.setEnabled(True)
            self.write_uuid_edit.setEnabled(True)
            if not self.ble_connected:
                self.lbl_conn_detail.setText(
                    "未连接。点击“扫描设备”后选择设备再连接（不按名称自动连接）；"
                    "连接前请确认 IMU 已开机。"
                )
            self.lbl_stats_save.setStyleSheet("")

    def _reset_preview(self) -> None:
        self.preview_parser = MotionStreamParser()
        self.preview_notif_id = 0
        self.preview_sample_count = 0
        self.preview_notification_count = 0
        self.preview_anomaly_count = 0
        self.preview_latest_sample = None
        self.preview_latest_ns = None
        self.preview_notif_times.clear()
        self.preview_notif_frames.clear()
        for dq in self.history.values():
            dq.clear()

    # ------------------------------------------------------------------ BLE 事件
    def _on_scan_clicked(self) -> None:
        if self.is_sim or self.ble_scanning or self.ble_connecting:
            return
        self.ble_scanning = True
        self.btn_scan.setEnabled(False)
        self.btn_scan.setText("扫描中...")
        self.lbl_conn_detail.setText("正在扫描附近 BLE 设备（约 8 秒），请稍候...")
        self.ble.scan_async(8.0)

    @Slot(list)
    def _on_devices_ready(self, devices: list[dict[str, Any]]) -> None:
        self.ble_scanning = False
        self.btn_scan.setText("扫描设备")
        if self.is_sim:
            return
        self.btn_scan.setEnabled(True)
        self.device_combo.clear()
        self.device_combo.addItem("请选择设备（请选择 WT 开头的 IMU）", None)
        if not devices:
            self.lbl_conn_detail.setText(
                "未扫描到 BLE 设备。请确认 IMU 已按按键开机并在电脑附近，可再次点击扫描。"
            )
            return
        wt_selected_index = 0  # 0 为占位项；未发现 WT 设备时不默认选中其他设备
        for dev in devices:
            name = str(dev.get("name") or "(未知名称)")
            is_wt = bool(dev.get("is_wt_prefixed"))
            tag = " [WT]" if is_wt else ""
            rssi = dev.get("rssi")
            rssi_text = f"{rssi} dBm" if rssi is not None else "信号未知"
            self.device_combo.addItem(
                f"{name}{tag}  {dev.get('address')}  ({rssi_text})", dev.get("address")
            )
            if is_wt and wt_selected_index == 0:
                wt_selected_index = self.device_combo.count() - 1
        self.device_combo.setCurrentIndex(wt_selected_index)
        if wt_selected_index == 0:
            self.lbl_conn_detail.setText(
                f"发现 {len(devices)} 个 BLE 设备，但未发现 WT 开头的 IMU。"
                "列表中的未知名称设备可能是手机/耳机/其他外设，不是本实验 IMU；"
                "请按按键唤醒 IMU（确认指示灯闪）后重新点击“扫描设备”。"
            )
        else:
            self.lbl_conn_detail.setText(
                f"发现 {len(devices)} 个设备，已优先显示 WT 设备并在下方预选。"
                "请确认所选设备是您的 IMU 后点击“连接 IMU”。"
            )

    @Slot(str)
    def _on_scan_failed(self, message: str) -> None:
        self.ble_scanning = False
        self.btn_scan.setText("扫描设备")
        if not self.is_sim:
            self.btn_scan.setEnabled(True)
        self.lbl_conn_detail.setText(message)
        self._show_error("BLE 扫描失败", message + "\n请确认电脑蓝牙已打开后重试。")

    def _on_connect_clicked(self) -> None:
        if self.is_sim:
            return
        if self.ble_connected:
            # 手动断开：若本组正在采集中，先确认并中止本组（保留已有数据）
            wf = self.workflow
            if (
                wf is not None
                and not wf.ended
                and wf.session is not None
                and not wf.session.ended
            ):
                ans = QMessageBox.question(
                    self,
                    "断开 IMU",
                    "当前本组正在采集/流程进行中。断开 IMU 将中止本组并保留已有数据，"
                    "未完成状态会记录。是否继续？",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if ans != QMessageBox.StandardButton.Yes:
                    return
                try:
                    summary = wf.abort("记录者手动断开 IMU", emergency=False)
                    self._show_block_summary(summary, "中止本组")
                except Exception as exc:  # noqa: BLE001
                    self._show_error("中止失败", str(exc))
                self._refresh_ui()
            self.ble_connecting = True
            self.btn_connect.setEnabled(False)
            self.btn_connect.setText("断开中...")
            self.lbl_conn_detail.setText("正在断开 IMU...")
            self.ble.disconnect_async()
            return
        if self.ble_connecting:
            return
        address = self.device_combo.currentData()
        if not address:
            self._show_error(
                "尚未选择设备",
                "请先点击“扫描设备”（若未看到 WT 开头设备，请唤醒 IMU 后重新扫描），"
                "在列表中选择您的 WT 设备后再点击“连接 IMU”。",
            )
            return
        selected_text = self.device_combo.currentText()
        if "[WT]" not in selected_text:
            ans = QMessageBox.question(
                self,
                "确认连接非 WT 设备？",
                "所选设备名称不是 WT 开头：\n"
                f"{selected_text}\n\n"
                "它可能是手机、耳机或其他蓝牙外设，而不是本实验的 WT9011DCL-BT50 IMU。\n"
                "请按按键唤醒 IMU 后重新扫描，选择 WT 开头且确实是 IMU 的设备。\n"
                "仍要尝试连接该设备吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
        set_rate = self.rate_set_combo.currentData()
        self.ble_connecting = True
        self.btn_connect.setEnabled(False)
        self.btn_connect.setText("连接中...")
        self.lbl_conn_detail.setText(
            "正在扫描定位设备并连接（最长约 15 秒扫描 + 连接），请保持 IMU 开机并在附近..."
        )
        self.ble.connect_async(
            str(address),
            set_rate=set_rate,
            notify_uuid=self.notify_uuid_edit.text().strip() or None,
            write_uuid=self.write_uuid_edit.text().strip() or None,
        )

    @Slot(dict)
    def _on_ble_connected(self, info: dict[str, Any]) -> None:
        self.ble_connecting = False
        self.ble_connected = True
        self.ble_info = info
        if self.is_sim:
            return
        self.btn_connect.setEnabled(True)
        self.btn_connect.setText("断开 IMU")
        self.lbl_conn_detail.setText(
            f"已连接：{info.get('name') or '(未知名称)'}  地址：{info.get('address')}\n"
            f"notify：{info.get('notify_uuid')}\n"
            f"速率配置："
            + (
                f"已发送指令设置 {info.get('configured_rate_hz')} Hz"
                if info.get("configured_rate_hz") is not None
                else "未修改设备配置（以实测速率为准）"
            )
        )
        self._reset_preview()
        if (
            self._ble_interrupted_active
            and self.workflow is not None
            and not self.workflow.ended
        ):
            try:
                self.workflow.mark_ble_reconnect("记录者重新连接 IMU")
                self._ble_interrupted_active = False
                QMessageBox.information(
                    self,
                    "IMU 已重新连接",
                    "已重新连接 IMU。此前断连造成的数据空缺仍被记录（非连续采集）；"
                    "流程保持暂停状态，请确认后点击“恢复流程”，或中止本组。",
                )
            except Exception as exc:  # noqa: BLE001
                self._show_error("记录重连信息失败", str(exc))
        self._refresh_ui()

    @Slot(str)
    def _on_connect_failed(self, message: str) -> None:
        self.ble_connecting = False
        self.ble_connected = False
        if not self.is_sim:
            self.btn_connect.setEnabled(True)
            self.btn_connect.setText("连接 IMU")
        self.lbl_conn_detail.setText(f"连接失败：{message}")
        hint = "\n\n请确认 IMU 已开机（按按键唤醒、指示灯闪烁）并在电脑附近，然后重新扫描。"
        if "notify 候选" in message:
            hint += (
                "\n如果所选设备不是 WT 开头（如“(未知名称)”），它就不是您的 IMU，"
                "请不要往 notify UUID 里填那些标准蓝牙 UUID；请重新扫描选择 WT 开头的设备。"
            )
        self._show_error("连接 IMU 失败", message + hint)
        self._refresh_ui()

    @Slot(str, bool)
    def _on_ble_disconnected(self, note: str, unexpected: bool) -> None:
        was_connecting_manual = self.ble_connecting
        self.ble_connecting = False
        self.ble_connected = False
        self.ble_info = None
        if self.is_sim:
            return
        self.btn_connect.setEnabled(True)
        self.btn_connect.setText("连接 IMU")
        if unexpected and self.workflow is not None and not self.workflow.ended:
            wf = self.workflow
            had_session = wf.session is not None and not wf.session.ended
            if had_session:
                try:
                    wf.mark_ble_disconnect(note)
                    self._ble_interrupted_active = True
                except Exception as exc:  # noqa: BLE001
                    self._show_error("记录断连异常失败", str(exc))
                self.lbl_conn_detail.setText(
                    f"IMU 意外断开：{note}\n本组已自动暂停并标记技术异常；"
                    "请重新连接后点击“恢复流程”，或中止本组。"
                )
                QMessageBox.warning(
                    self,
                    "IMU 连接意外断开",
                    f"{note}\n\n已自动暂停流程并标记技术异常（非连续采集）。\n"
                    "请重新连接 IMU 后点击“恢复流程”，或使用“中止本组/紧急中止”保留数据。",
                )
            else:
                self.lbl_conn_detail.setText(f"IMU 连接断开：{note}")
        else:
            if was_connecting_manual:
                self.lbl_conn_detail.setText(f"已断开：{note}")
            else:
                self.lbl_conn_detail.setText(
                    f"IMU 连接断开：{note}\n可重新扫描/连接；如采集中断会明确标记数据空缺。"
                )
        self._refresh_ui()

    # ------------------------------------------------------------------ 通知处理
    @Slot(bytes)
    def _handle_notification_bytes(self, data: bytes) -> None:
        now_ns = time.monotonic_ns()
        self.preview_notification_count += 1
        self.preview_notif_id += 1
        result = self.preview_parser.feed(bytes(data), self.preview_notif_id)
        self.preview_anomaly_count += len(result.anomalies)
        frames = result.frames
        if frames:
            self.preview_notif_times.append(now_ns)
            self.preview_notif_frames.append(len(frames))
            for frame in frames:
                s = frame.sample
                self.preview_sample_count += 1
                self.preview_latest_sample = s
                self.preview_latest_ns = now_ns
                self.history["az_g"].append(s.az_g)
                self.history["acc_norm"].append(s.acceleration_norm_g())
                self.history["wx_deg_s"].append(s.wx_deg_s)
                self.history["wy_deg_s"].append(s.wy_deg_s)
                self.history["wz_deg_s"].append(s.wz_deg_s)
                self.history["roll_deg"].append(s.roll_deg)
                self.history["pitch_deg"].append(s.pitch_deg)
                self.history["yaw_deg"].append(s.yaw_deg)
        if self.workflow is not None and not self.workflow.ended:
            try:
                self.workflow.on_imu_notification(bytes(data))
            except Exception as exc:  # noqa: BLE001
                if self._file_error is None:
                    self._file_error = str(exc)
                    self._show_error(
                        "写入/处理 IMU 数据失败",
                        f"保存 IMU 数据时出错：{exc}\n已采集的数据仍尽量保留在本组 imu/ 目录；"
                        "请检查磁盘空间/权限后再决定是否中止本组。",
                    )

    def _sim_tick(self) -> None:
        if not self.is_sim:
            return
        frames = []
        for _ in range(4):
            self._sim_counter += 1
            t = self._sim_counter / 100.0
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
        self._handle_notification_bytes(b"".join(frames))

    # ------------------------------------------------------------------ 被试 / 创建组
    def _on_save_subject(self) -> None:
        try:
            collection = self.collection_combo.currentData()
            info = self.wb.save_subject(self._collect_subject(), collection_type=collection)
            self.lbl_note_status.setText(
                f"被试 {info['subject_id']} 信息已保存/更新（{self.clock.utc_iso()}）。"
            )
            QMessageBox.information(
                self,
                "被试信息已保存",
                f"被试 {info['subject_id']} 的基本信息已保存到 subject.json。\n"
                "历史组 metadata 中的参数快照不会被改变。",
            )
        except (ValidationError, WorkflowError) as exc:
            self._show_error("被试信息校验失败", str(exc))
        except Exception as exc:  # noqa: BLE001
            self._show_error("保存被试信息失败", str(exc))

    def _collect_imu_settings(self) -> dict[str, Any]:
        wear_note = self.wear_note_edit.text().strip()
        if self.is_sim:
            return {
                "device": {
                    "name": "SIMULATED_IMU",
                    "address": "SIMULATED",
                    "notify_uuid": "SIMULATED",
                    "write_uuid": None,
                },
                "configured_rate_hz": 100,
                "rate_configuration": "simulated",
                "wear_orientation_note": wear_note,
            }
        if not self.ble_connected or not self.ble_info:
            raise ValidationError("IMU 尚未连接：请先在左侧“扫描设备”并点击“连接 IMU”。")
        info = self.ble_info
        return {
            "device": {
                "name": info.get("name", ""),
                "address": info.get("address", ""),
                "notify_uuid": info.get("notify_uuid", ""),
                "write_uuid": info.get("write_uuid"),
            },
            "configured_rate_hz": info.get("configured_rate_hz"),
            "rate_configuration": info.get(
                "rate_configuration", "unchanged_device_default"
            ),
            "wear_orientation_note": wear_note,
        }

    def _collect_video_settings(self) -> dict[str, Any]:
        return {
            "device": self.video_device_edit.text().strip() or None,
            "resolution": self.video_res_edit.text().strip() or None,
            "nominal_fps": self.video_fps_edit.text().strip() or None,
            "source": "manual_input",
        }

    def _on_create_block(self) -> None:
        if self.workflow is not None and not self.workflow.ended:
            self._show_error("已有进行中的组", "请先完成、中止或紧急中止当前组，再创建新组。")
            return
        try:
            subject = normalize_subject(self._collect_subject())
            if subject["left_leg_cm"] > subject["height_cm"] or subject["right_leg_cm"] > subject["height_cm"]:
                raise ValidationError("腿长不能大于身高，请检查输入。")
            actual_text = self.actual_set_edit.text().strip()
            actual_value: Any = None if not actual_text else actual_text
            imu_settings = self._collect_imu_settings()
            request = BlockRequest(
                subject_id=subject["subject_id"],
                collection_type=self.collection_combo.currentData(),
                support_leg=self.support_leg_combo.currentData(),
                distance_ratio=float(self.ratio_combo.currentData()),
                expected_trials=int(self.expected_trials_spin.value()),
                actual_set_distance_cm=actual_value,
                note=self.block_note_edit.text().strip(),
                video_settings=self._collect_video_settings(),
                imu_settings=imu_settings,
                video_enabled=bool(self.record_video_check.isChecked()),
            )
            wf = self.wb.create_block(subject, request)
        except (ValidationError, WorkflowError) as exc:
            self._show_error("无法创建新组", str(exc))
            return
        except Exception as exc:  # noqa: BLE001
            self._show_error("创建新组失败", str(exc))
            return

        if self.workflow is not None and self.workflow.ended:
            self._close_workflow_ref()
        self.workflow = wf
        self._file_error = None
        self._last_flush_text = "—"
        self._ble_interrupted_active = False
        for cb in self.outcome_checks.values():
            cb.setChecked(False)
        self.trial_note_edit.clear()
        self.experiment_note_edit.clear()
        self.lbl_note_status.setText("")
        self._refresh_block_info()
        self._refresh_ui()
        video_note = (
            ""
            if wf.metadata.get("video_enabled", True)
            else "\n本组设置为“未录像”（熟悉练习/预实验）：不会提示录像/同步动作，video/ 保持为空，索引中标记未录像。"
        )
        QMessageBox.information(
            self,
            "新组已创建",
            f"组编号：{wf.block_id}\n全局拍摄顺序号：#{wf.recording_order}\n"
            f"IMU 目录（已建）：{wf.imu_dir}\n空视频目录（已建）：{wf.video_dir}\n"
            + video_note
            + "\n\n"
            + ("请点击“开始采集本组”开始（模拟模式）。" if self.is_sim else "确认 IMU 已连接后，请点击“开始采集本组”。")
            + "\n请记住拍摄顺序号，便于实验后按顺序手动归档视频。",
        )

    def _refresh_block_info(self) -> None:
        wf = self.workflow
        if wf is None:
            self.lbl_recording_order.setText("拍摄顺序号：#—")
            self.lbl_imu_path.setText("IMU 保存目录：—")
            self.lbl_video_path.setText("空视频目录：—")
            return
        self.lbl_recording_order.setText(
            f"组 {wf.block_id} · 拍摄顺序号：#{wf.recording_order}\n"
            f"{COLLECTION_LABELS_ZH.get(wf.metadata.get('collection_type'), '')} · "
            f"{'左腿' if wf.support_leg == 'L' else '右腿'} "
            f"{RATIO_LABELS_ZH.get(wf.distance_ratio, str(wf.distance_ratio))} · "
            f"目标 {wf.target_distance_cm:g} cm"
            + ("" if wf.metadata.get("video_enabled", True) else " · 本组未录像")
        )
        self.lbl_imu_path.setText(f"IMU 保存目录：{wf.imu_dir}")
        self.lbl_video_path.setText(f"空视频目录：{wf.video_dir}")

    def _close_workflow_ref(self) -> None:
        wf = self.workflow
        if wf is not None:
            try:
                wf.close()
            except Exception:
                pass

    # ------------------------------------------------------------------ 流程动作
    def _action_error(self, title: str, exc: Exception) -> None:
        if isinstance(exc, (WorkflowError, ValidationError)):
            self._show_error(title, str(exc))
        else:
            self._show_error(title, f"{type(exc).__name__}: {exc}")

    def _on_start_block(self) -> None:
        wf = self.workflow
        if wf is None or wf.ended:
            return
        if not self.is_sim and not self.ble_connected:
            self._show_error(
                "IMU 未连接",
                "真实采集前需要先连接 IMU：请在左侧点击“扫描设备”，选择 WT 设备并点击“连接 IMU”，"
                "看到“已连接”后再开始采集本组。",
            )
            return
        try:
            result = wf.start()
        except Exception as exc:  # noqa: BLE001
            self._action_error("开始采集失败", exc)
            return
        if "video_start_cue" in result:
            self._play_sound("video_start")
        else:
            self._play_sound("trial")
        self._refresh_ui()

    def _on_video_started(self) -> None:
        wf = self.workflow
        if wf is None:
            return
        try:
            wf.confirm_video_start()
        except Exception as exc:  # noqa: BLE001
            self._action_error("确认视频已开始失败", exc)
            return
        self._refresh_ui()

    def _on_sync_start_done(self) -> None:
        wf = self.workflow
        if wf is None:
            return
        try:
            wf.confirm_sync_start()
        except Exception as exc:  # noqa: BLE001
            self._action_error("确认开始同步动作失败", exc)
            return
        self._play_sound("trial")
        self._refresh_ui()

    def _on_ready(self) -> None:
        wf = self.workflow
        if wf is None:
            return
        try:
            wf.confirm_ready()
        except Exception as exc:  # noqa: BLE001
            self._action_error("确认准备完成失败", exc)
            return
        self._play_sound("jump")
        self._refresh_ui()

    def _on_mark_landing(self) -> None:
        wf = self.workflow
        if wf is None:
            return
        try:
            wf.mark_landing()
        except Exception as exc:  # noqa: BLE001
            self._action_error("标记落地失败", exc)
            return
        self._refresh_ui()

    def _on_release(self) -> None:
        wf = self.workflow
        if wf is None:
            return
        try:
            wf.release_trial()
        except Exception as exc:  # noqa: BLE001
            self._action_error("发出放脚提示失败", exc)
            return
        self._play_sound("release")
        self._refresh_ui()

    def _on_force_release(self) -> None:
        wf = self.workflow
        if wf is None or wf.ended:
            return
        ans = QMessageBox.question(
            self,
            "强制放行",
            "强制放行会记录“未满落地后保持时长/提前放行”，不会伪造落地后满 5 秒。\n"
            "仅在失衡、不适或其他安全/异常情况下使用。确认强制发出“可以放脚，休息”提示？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        try:
            wf.release_trial(force=True, note="记录者确认强制放行")
        except Exception as exc:  # noqa: BLE001
            self._action_error("强制放行失败", exc)
            return
        self._play_sound("release")
        self._refresh_ui()

    def _on_trial_end(self) -> None:
        wf = self.workflow
        if wf is None:
            return
        outcomes = [code for code, cb in self.outcome_checks.items() if cb.isChecked()]
        note = self.trial_note_edit.text().strip()
        try:
            result = wf.record_trial_outcome(outcomes, note=note)
        except Exception as exc:  # noqa: BLE001
            self._action_error("保存本次情况失败", exc)
            return
        for cb in self.outcome_checks.values():
            cb.setChecked(False)
        self.trial_note_edit.clear()
        if result.get("completed_without_video"):
            self._show_block_summary(result.get("summary") or wf.summary(), "本组完成（未录像）")
            self._refresh_ui()
            return
        if "sync_end_cue" in result:
            self._play_sound("release")
        self._refresh_ui()

    def _on_next_trial(self) -> None:
        wf = self.workflow
        if wf is None:
            return
        force = False
        status = wf.rest_status()
        if wf.state == STATE_TRIAL_REST and not status.get("allowed", False):
            ans = QMessageBox.question(
                self,
                "休息时间未满",
                f"{status.get('message', '')}\n是否提前开始下一次试次？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
            force = True
        try:
            wf.confirm_next_trial(force=force)
        except Exception as exc:  # noqa: BLE001
            self._action_error("开始下一次动作失败", exc)
            return
        self._play_sound("trial")
        self._refresh_ui()

    def _on_sync_end_done(self) -> None:
        wf = self.workflow
        if wf is None:
            return
        try:
            wf.confirm_sync_end()
        except Exception as exc:  # noqa: BLE001
            self._action_error("确认结束同步动作失败", exc)
            return
        self._play_sound("video_stop")
        self._refresh_ui()

    def _on_video_stopped(self) -> None:
        wf = self.workflow
        if wf is None:
            return
        try:
            summary = wf.confirm_video_stopped()
        except Exception as exc:  # noqa: BLE001
            self._action_error("结束本组保存失败", exc)
            return
        self._show_block_summary(summary, "本组正常完成")
        self._refresh_ui()

    def _on_pause_toggle(self) -> None:
        wf = self.workflow
        if wf is None or wf.ended:
            return
        try:
            if wf.paused:
                wf.resume("记录者恢复流程")
            else:
                wf.pause("记录者暂停流程推进（IMU/视频继续）")
        except Exception as exc:  # noqa: BLE001
            self._action_error("暂停/恢复失败", exc)
            return
        self._refresh_ui()

    def _on_abort(self) -> None:
        wf = self.workflow
        if wf is None or wf.ended:
            return
        ans = QMessageBox.question(
            self,
            "中止本组",
            "确认中止本组？\n已采集的 IMU 数据、事件与试次记录会保留，状态标记为 aborted（未完成）。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        try:
            summary = wf.abort("记录者中止本组", emergency=False)
        except Exception as exc:  # noqa: BLE001
            self._action_error("中止本组失败", exc)
            return
        self._show_block_summary(summary, "本组已中止")
        self._refresh_ui()

    def _on_emergency(self) -> None:
        wf = self.workflow
        if wf is None or wf.ended:
            return
        ans = QMessageBox.question(
            self,
            "紧急中止",
            "紧急中止：安全优先！\n将直接停止当前动作与数据记录，保留已有数据和原因，"
            "不要求继续完成剩余同步动作。\n确认紧急中止本组？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        try:
            summary = wf.abort("紧急中止（安全优先）", emergency=True)
        except Exception as exc:  # noqa: BLE001
            self._action_error("紧急中止失败", exc)
            return
        self._show_block_summary(summary, "本组已紧急中止")
        self._refresh_ui()

    def _on_open_block_dir(self) -> None:
        wf = self.workflow
        if wf is None:
            return
        try:
            if sys.platform.startswith("win"):
                os.startfile(str(wf.block_dir))  # type: ignore[attr-defined]
            else:
                QMessageBox.information(self, "本组目录", str(wf.block_dir))
        except Exception as exc:  # noqa: BLE001
            self._show_error("打开目录失败", str(exc))

    def _on_save_note(self) -> None:
        wf = self.workflow
        if wf is None or wf.ended:
            self._show_error("无法保存备注", "当前没有进行中的组。")
            return
        text = self.experiment_note_edit.toPlainText().strip()
        if not text:
            self.lbl_note_status.setText("备注为空，未保存。")
            return
        try:
            wf.add_experiment_note(text)
        except Exception as exc:  # noqa: BLE001
            self._show_error("保存备注失败", str(exc))
            return
        self.experiment_note_edit.clear()
        self.lbl_note_status.setText(f"备注已保存到 metadata（{time.strftime('%H:%M:%S')}）。")

    def _show_block_summary(self, summary: dict[str, Any], title: str) -> None:
        wf = self.workflow
        quality_text = ""
        if wf is not None:
            measured = (wf.metadata.get("imu") or {}).get("measured")
            if measured:
                quality_text = (
                    f"\n\nIMU 质量摘要：有效样本 {measured.get('valid_samples')}，"
                    f"实测速率 {measured.get('average_valid_sample_rate_hz')} Hz，"
                    f"解析异常 {measured.get('parse_anomalies')}，"
                    f"中断恢复 {measured.get('interruptions')} 次"
                )
        QMessageBox.information(
            self,
            title,
            f"组编号：{summary.get('block_id')}\n"
            f"拍摄顺序号：#{summary.get('recording_order')}\n"
            f"状态：{summary.get('status')}\n"
            f"完成次数：{summary.get('completed_trials')}/{summary.get('expected_trials')}\n\n"
            f"IMU 保存目录：{summary.get('imu_dir')}\n"
            f"空视频目录：{summary.get('video_dir')}"
            + quality_text
            + "\n\n视频目录保持为空，请按前述拍摄顺序号日后手动归档手机视频。",
        )

    # ------------------------------------------------------------------ 定时任务
    def _flush_tick(self) -> None:
        wf = self.workflow
        if wf is None or wf.ended:
            return
        try:
            wf.flush_imu()
            if wf.session is not None and not wf.session.ended:
                self._last_flush_text = time.strftime("%H:%M:%S")
        except Exception as exc:  # noqa: BLE001
            if self._file_error is None:
                self._file_error = str(exc)
                self._show_error(
                    "写入文件失败",
                    f"定时刷新 IMU 数据失败：{exc}\n请检查磁盘空间/权限；已写入内容尽量保留。",
                )

    def _tick_ui(self) -> None:
        self._refresh_ui()

    def _compute_preview_rate(self) -> float | None:
        if len(self.preview_notif_times) < 2:
            return None
        span = self.preview_notif_times[-1] - self.preview_notif_times[0]
        if span <= 0:
            return None
        # 除首个通知外，其余通知内帧数之和 / 时间跨度
        samples_after_first = sum(list(self.preview_notif_frames)[1:])
        return round(samples_after_first / (span / 1e9), 2)

    def _refresh_ui(self) -> None:
        wf = self.workflow
        sim = self.is_sim

        # ---- 顶部连接与统计 ----
        if sim:
            self.lbl_conn_header.setText("模拟数据源（内部合成，非真实 IMU）")
            self.lbl_conn_header.setStyleSheet("color:#b45309;")
        elif self.ble_connected and self.ble_info:
            name = self.ble_info.get("name") or "(未知名称)"
            self.lbl_conn_header.setText(f"IMU 已连接：{name}")
            self.lbl_conn_header.setStyleSheet("color:#15803d;")
        elif self.ble_connecting:
            self.lbl_conn_header.setText("IMU 连接中...")
            self.lbl_conn_header.setStyleSheet("color:#1d4ed8;")
        else:
            self.lbl_conn_header.setText("IMU 未连接")
            self.lbl_conn_header.setStyleSheet("color:#b91c1c;")

        self.lbl_stats_samples.setText(
            f"实时样本 {self.preview_sample_count}"
            f"（通知 {self.preview_notification_count}，异常 {self.preview_anomaly_count}）"
        )
        rate = self._compute_preview_rate()
        self.lbl_stats_rate.setText(f"实测速率 {rate:.2f} Hz" if rate is not None else "实测速率 —")
        if wf is not None:
            start = wf.metadata.get("start")
            end = wf.metadata.get("end")
            if end:
                duration = float(end.get("elapsed_s") or 0.0)
            elif start:
                duration = max(0.0, (self.clock.monotonic_ns() - int(start["monotonic_ns"])) / 1e9)
            else:
                duration = 0.0
        else:
            duration = 0.0
        self.lbl_stats_duration.setText(f"本组时长 {duration:.1f} s")

        if self._file_error:
            self.lbl_stats_save.setText(f"文件：写入错误（{self._file_error[:40]}）")
            self.lbl_stats_save.setStyleSheet("color:#b91c1c;font-weight:bold;")
        elif wf is None:
            self.lbl_stats_save.setText("文件：未开始")
            self.lbl_stats_save.setStyleSheet("")
        elif wf.ended:
            self.lbl_stats_save.setText(f"文件：已保存并关闭（{wf.metadata.get('status')}）")
            self.lbl_stats_save.setStyleSheet("color:#15803d;font-weight:bold;")
        elif wf.session is not None and not wf.session.ended:
            self.lbl_stats_save.setText(f"文件：保存中（最近刷新 {self._last_flush_text}）")
            self.lbl_stats_save.setStyleSheet("color:#1d4ed8;")
        else:
            self.lbl_stats_save.setText("文件：等待开始采集")
            self.lbl_stats_save.setStyleSheet("")

        # ---- 大字提示 ----
        if wf is None:
            self.lbl_block_title.setText("尚未创建本组")
            if sim:
                self.lbl_prompt.setText("模拟模式已开启：请在左侧创建新组并开始模拟流程")
            else:
                self.lbl_prompt.setText("请先在左侧扫描并连接 IMU，然后创建新组")
            self.lbl_hint.setText("提示：真实采集需要 IMU 已连接；也可以切换到模拟模式演示完整流程（不写入真实数据）。")
        else:
            coll = COLLECTION_LABELS_ZH.get(wf.metadata.get("collection_type"), "")
            leg_label = "左腿" if wf.support_leg == "L" else "右腿"
            ratio_label = RATIO_LABELS_ZH.get(wf.distance_ratio, str(wf.distance_ratio))
            progress = f"进度 {wf.completed_trials}/{wf.expected_trials}"
            if wf.current_trial_index > 0:
                progress += f" · 当前第 {wf.current_trial_index}/{wf.expected_trials} 次"
            self.lbl_block_title.setText(
                f"组 {wf.block_id} · 拍摄顺序 #{wf.recording_order} · {coll}（SIMULATED）"
                if sim
                else f"组 {wf.block_id} · 拍摄顺序 #{wf.recording_order} · {coll}"
            )
            self.lbl_block_title.setText(
                self.lbl_block_title.text()
                + f" · {leg_label} {ratio_label} · 目标 {wf.target_distance_cm:g} cm · {progress}"
            )
            prompt = wf.current_prompt()
            if wf.paused:
                prompt = "【已暂停】" + prompt
            self.lbl_prompt.setText(prompt)
            self.lbl_hint.setText(self._build_hint(wf))

        # ---- 实时数值 ----
        s = self.preview_latest_sample
        if s is None:
            self.lbl_imu_acc.setText("加速度(g)：—")
            self.lbl_imu_gyro.setText("角速度(°/s)：—")
            self.lbl_imu_angle.setText("角度(°)：—")
            self.lbl_imu_norm.setText("|a| = — g    最后接收：—")
        else:
            age_text = "—"
            if self.preview_latest_ns is not None:
                age_text = f"{max(0.0, (time.monotonic_ns() - self.preview_latest_ns) / 1e9):.2f} s 前"
            self.lbl_imu_acc.setText(
                f"加速度(g)：X={s.ax_g:+.3f} Y={s.ay_g:+.3f} Z={s.az_g:+.3f}"
            )
            self.lbl_imu_gyro.setText(
                f"角速度(°/s)：X={s.wx_deg_s:+.2f} Y={s.wy_deg_s:+.2f} Z={s.wz_deg_s:+.2f}"
            )
            self.lbl_imu_angle.setText(
                f"角度(°)：Roll={s.roll_deg:+.2f} Pitch={s.pitch_deg:+.2f} Yaw={s.yaw_deg:+.2f}"
            )
            self.lbl_imu_norm.setText(
                f"|a| = {s.acceleration_norm_g():.3f} g    最后接收：{age_text}"
            )

        # ---- 曲线（5Hz 刷新即可，预览不阻塞写入） ----
        self._tick_counter += 1
        if self._tick_counter % 2 == 0:
            key = self.plot_channel_combo.currentData()
            meta = {
                "az_g": ("加速度 Z", "g", "#2563eb"),
                "acc_norm": ("加速度模长 |a|", "g", "#0891b2"),
                "wx_deg_s": ("角速度 X", "°/s", "#dc2626"),
                "wy_deg_s": ("角速度 Y", "°/s", "#d97706"),
                "wz_deg_s": ("角速度 Z", "°/s", "#7c3aed"),
                "roll_deg": ("Roll 角", "°", "#16a34a"),
                "pitch_deg": ("Pitch 角", "°", "#16a34a"),
                "yaw_deg": ("Yaw 角", "°", "#16a34a"),
            }[key]
            self.plot_widget.set_trace(
                list(self.history[key]), title=meta[0], unit=meta[1], color=meta[2]
            )

        # ---- 按钮状态 ----
        self._update_button_states(wf, sim)
        self._update_mode_controls(wf, sim)

        # ---- 本组信息 ----
        self._refresh_block_info()

    def _build_hint(self, wf: BlockWorkflow) -> str:
        if wf.ended:
            return "本组流程已结束。可创建下一组；无需导入或检查视频文件，请按拍摄顺序号归档录像。"
        if wf.paused:
            return "流程已暂停：IMU/视频如仍在记录则继续保存（不丢数据）；点击“恢复流程”继续。"
        if wf.state == STATE_CREATED:
            if not wf.metadata.get("video_enabled", True):
                return (
                    "本组已创建为“未录像”（熟悉练习/预实验）：点击“开始采集本组”后"
                    "直接进入试次，不提示录像/同步动作；video/ 保持为空并标记未录像。"
                )
            return "本组已创建，imu/ 与空 video/ 已建立。确认 IMU 已连接后点击“开始采集本组”。"
        if wf.state == STATE_AWAITING_VIDEO_START:
            return "请记录者手动点击手机开始录像，然后点击“视频已开始”确认（未确认前不开始同步动作/跳跃）。"
        if wf.state == STATE_AWAITING_SYNC_START:
            return "请让被试双脚站稳，按提示做两次轻微前倾并回正；完成后点击“开始同步动作已完成”。"
        if wf.state == STATE_TRIAL_READY:
            return "请被试单腿站立约 2 秒准备好后，点击“已准备好”发出跳跃提示。"
        if wf.state == STATE_TRIAL_JUMPING:
            st = wf.release_status()
            if wf.has_unmarked_landing:
                return "尚未标记落地（可选）：可直接点击“可以放脚，休息”，但会记录“不能确认落地后满5秒”；建议按“确认落地”做粗略计时。"
            if not st.get("allowed", False):
                return (
                    f"已记录粗略落地标记：请保持单腿站立，约还需 {float(st.get('remaining_s') or 0):.1f} 秒"
                    "后才可显示“可以放脚，休息”（若实际落地较晚请延后；标记不是精确接触时刻）。"
                )
            return "已满足落地后保持时长，可以点击“可以放脚，休息”。"
        if wf.state == STATE_TRIAL_RELEASE_PROMPTED:
            return "请勾选本次情况（可多选，未填留空，未知选“未知”）并填写备注，然后点击“结束本次并保存情况”。"
        if wf.state == STATE_TRIAL_REST:
            st = wf.rest_status()
            if not st.get("allowed", False):
                return f"组内休息：{st.get('message', '')}；可延长，下一次由记录者确认开始。"
            return "休息时间已足够；请被试准备好后点击“下一次动作（第 n 次请准备）”。"
        if wf.state == STATE_AWAITING_SYNC_END:
            return "请让被试双脚站稳，完成结束同步动作后点击“结束同步动作已完成”，随后提示停止录像。"
        if wf.state == STATE_AWAITING_VIDEO_STOP:
            return "请记录者手动停止手机录像，然后点击“视频已停止（结束本组并保存 IMU）”。"
        return ""

    def _update_button_states(self, wf: BlockWorkflow | None, sim: bool) -> None:
        active = wf is not None and not wf.ended
        can_act = active and not wf.paused  # type: ignore[union-attr]
        state = wf.state if wf is not None else ""
        release_ok = False
        if can_act and state == STATE_TRIAL_JUMPING:
            release_ok = bool(wf.release_status().get("allowed"))  # type: ignore[union-attr]

        self.btn_create_block.setEnabled(wf is None or wf.ended)
        self.btn_start.setEnabled(can_act and state == STATE_CREATED)
        self.btn_video_started.setEnabled(can_act and state == STATE_AWAITING_VIDEO_START)
        self.btn_sync_start_done.setEnabled(can_act and state == STATE_AWAITING_SYNC_START)
        self.btn_ready.setEnabled(can_act and state == STATE_TRIAL_READY)
        self.btn_landing.setEnabled(
            can_act and state == STATE_TRIAL_JUMPING and not wf.landing_marked  # type: ignore[union-attr]
        )
        self.btn_release.setEnabled(can_act and release_ok)
        self.btn_force_release.setEnabled(can_act and state == STATE_TRIAL_JUMPING)
        self.btn_trial_end.setEnabled(can_act and state == STATE_TRIAL_RELEASE_PROMPTED)
        self.btn_next_trial.setEnabled(can_act and state == STATE_TRIAL_REST)
        self.btn_sync_end_done.setEnabled(can_act and state == STATE_AWAITING_SYNC_END)
        self.btn_video_stopped.setEnabled(can_act and state == STATE_AWAITING_VIDEO_STOP)
        self.btn_pause.setEnabled(active)
        self.btn_pause.setText("恢复流程" if (wf is not None and wf.paused) else "暂停流程")
        self.btn_abort.setEnabled(active)
        self.btn_emergency.setEnabled(active)
        self.btn_open_dir.setEnabled(wf is not None)
        self.btn_save_note.setEnabled(active)

    def _update_mode_controls(self, wf: BlockWorkflow | None, sim: bool) -> None:
        active = wf is not None and not wf.ended
        self.radio_real.setEnabled(not active)
        self.radio_sim.setEnabled(not active)
        if sim:
            self.btn_scan.setEnabled(False)
            self.btn_connect.setEnabled(False)
        else:
            self.btn_scan.setEnabled(not self.ble_scanning and not self.ble_connecting)
            self.btn_scan.setText("扫描中..." if self.ble_scanning else "扫描设备")
            self.btn_connect.setEnabled(not self.ble_connecting)
            if self.ble_connecting:
                self.btn_connect.setText(
                    "断开中..." if self.ble_connected else "连接中..."
                )
            else:
                self.btn_connect.setText("断开 IMU" if self.ble_connected else "连接 IMU")

    # ------------------------------------------------------------------ 全屏
    def _toggle_fullscreen(self) -> None:
        if self.isFullScreen():
            self.showNormal()
            self.btn_fullscreen.setText("全屏 (F11)")
        else:
            self.showFullScreen()
            self.btn_fullscreen.setText("退出全屏 (Esc)")

    def _exit_fullscreen(self) -> None:
        if self.isFullScreen():
            self.showNormal()
            self.btn_fullscreen.setText("全屏 (F11)")

    # ------------------------------------------------------------------ 关闭
    def closeEvent(self, event: Any) -> None:  # noqa: N802
        wf = self.workflow
        if wf is not None and not wf.ended:
            ans = QMessageBox.question(
                self,
                "确认退出",
                "当前有未结束的组。\n退出将中止本组（状态 aborted，保留已采数据、原因和未完成状态），"
                "并尝试断开 IMU。\n确认退出？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            try:
                wf.abort("程序关闭，记录者确认退出", emergency=False)
            except Exception:
                try:
                    wf.flush_imu()
                except Exception:
                    pass
        try:
            if self.sim_timer.isActive():
                self.sim_timer.stop()
            self.ui_timer.stop()
            self.flush_timer.stop()
            self.ble.shutdown()
        except Exception:
            pass
        event.accept()


# --------------------------------------------------------------------- 入口
def main(argv: list[str] | None = None) -> int:
    app = QApplication(argv if argv is not None else sys.argv)
    app.setApplicationName("BalanceCollector 实验采集工作台")
    app.setStyle("Fusion")
    font = QFont("Microsoft YaHei UI", 10)
    app.setFont(font)
    window = MainWindow()
    window.show()
    return app.exec()
