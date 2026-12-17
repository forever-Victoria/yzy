"""阶段 2 数据模型与校验：被试信息、实验条件、试次结果、视频/IMU 设置。"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Iterable

from . import SCHEMA_VERSION

COLLECTION_TYPES = ("familiar", "pilot", "formal")
# 熟悉练习(familiar)与预实验(pilot)都存放在 pilot/ 目录，通过 metadata 的 collection_type 区分
COLLECTION_DIR_MAP = {"familiar": "pilot", "pilot": "pilot", "formal": "formal"}
DISTANCE_RATIOS = (0.5, 0.75, 1.0)
SUPPORT_LEGS = ("L", "R")
LEG_LABELS_ZH = {"L": "左腿", "R": "右腿"}
RATIO_LABELS_ZH = {0.5: "50%", 0.75: "75%", 1.0: "100%"}
COLLECTION_LABELS_ZH = {"familiar": "熟悉练习", "pilot": "预实验", "formal": "正式实验"}

# 试次结果代码：允许多项，不把未达目标等同补偿落脚；unknown 与留空（未填）分开保留
OUTCOME_CODES = (
    "normal_complete",
    "compensatory_step",
    "off_target",
    "not_completed",
    "technical_issue",
    "other",
    "unknown",
)
OUTCOME_LABELS_ZH = {
    "normal_complete": "正常完成",
    "compensatory_step": "补偿落脚",
    "off_target": "偏离目标",
    "not_completed": "未完成",
    "technical_issue": "技术异常",
    "other": "其他",
    "unknown": "未知",
}

SUBJECT_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
SUGGESTED_SUBJECT_IDS = ("S01", "S02", "S03", "S04")


class ValidationError(ValueError):
    """输入校验失败。"""


def _as_float(value: Any, name: str) -> float:
    if isinstance(value, bool) or value is None or value == "":
        raise ValidationError(f"{name} 必须是数值")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"{name} 必须是数值，当前为：{value!r}") from exc
    if not math.isfinite(number):
        raise ValidationError(f"{name} 必须是有限数值")
    return number


def _clean_text(value: Any, max_len: int = 2000) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if len(text) > max_len:
        raise ValidationError(f"文本过长（最多 {max_len} 字符）")
    return text


def normalize_subject(data: dict[str, Any]) -> dict[str, Any]:
    """校验并规范化被试信息（不使用姓名，按编号匿名管理）。"""
    if not isinstance(data, dict):
        raise ValidationError("被试信息必须是字典")
    subject_id = str(data.get("subject_id", "")).strip()
    if not SUBJECT_ID_PATTERN.match(subject_id):
        raise ValidationError(
            "被试编号只能包含字母、数字、下划线或连字符，长度 1–32，"
            "且不能包含路径分隔符（建议使用 S01–S04）"
        )
    height = _as_float(data.get("height_cm"), "身高(height_cm)")
    if not (100.0 <= height <= 250.0):
        raise ValidationError("身高(height_cm) 应在 100–250 cm 之间")
    left = _as_float(data.get("left_leg_cm"), "左腿长(left_leg_cm)")
    right = _as_float(data.get("right_leg_cm"), "右腿长(right_leg_cm)")
    for label, leg in (("左腿长", left), ("右腿长", right)):
        if not (40.0 <= leg <= 150.0):
            raise ValidationError(f"{label} 应在 40–150 cm 之间")
        if leg > height:
            raise ValidationError(f"{label}（{leg} cm）不能大于身高（{height} cm）")
    dominant_raw = str(data.get("dominant_leg", "unknown") or "unknown").strip().lower()
    dominant_map = {
        "left": "left",
        "l": "left",
        "左": "left",
        "right": "right",
        "r": "right",
        "右": "right",
        "unknown": "unknown",
        "未知": "unknown",
        "": "unknown",
    }
    if dominant_raw not in dominant_map:
        raise ValidationError("惯用腿只能是 left / right / unknown")
    return {
        "schema_version": SCHEMA_VERSION,
        "subject_id": subject_id,
        "height_cm": round(height, 2),
        "left_leg_cm": round(left, 2),
        "right_leg_cm": round(right, 2),
        "dominant_leg": dominant_map[dominant_raw],
        "footwear": _clean_text(data.get("footwear", ""), 200),
        "notes": _clean_text(data.get("notes", ""), 1000),
    }


def normalize_video_settings(settings: dict[str, Any] | None) -> dict[str, Any]:
    """可选的视频设置（仅记录人工填写的标称参数，不涉及文件/导入）。"""
    if not settings:
        return {
            "device": None,
            "resolution": None,
            "nominal_fps": None,
            "source": "not_provided",
            "note": "未填写视频设置；如需记录可手动补充设备/分辨率/标称帧率。",
        }
    device = settings.get("device")
    resolution = settings.get("resolution")
    nominal_fps = settings.get("nominal_fps")
    device_s = _clean_text(device, 200) if device not in (None, "") else None
    resolution_s = _clean_text(resolution, 100) if resolution not in (None, "") else None
    fps_v: float | None = None
    if nominal_fps not in (None, ""):
        fps_v = _as_float(nominal_fps, "标称帧率(nominal_fps)")
        if not (0 < fps_v <= 1000):
            raise ValidationError("标称帧率(nominal_fps) 应大于 0 且不超过 1000")
        fps_v = round(fps_v, 3)
    provided = any(v is not None for v in (device_s, resolution_s, fps_v))
    return {
        "device": device_s,
        "resolution": resolution_s,
        "nominal_fps": fps_v,
        "source": "manual_input" if provided else "not_provided",
        "note": "以上为人工填写的设备/标称参数，不是实测帧率；不代表视频文件名或导入状态。",
    }


def normalize_imu_settings(settings: dict[str, Any] | None) -> dict[str, Any]:
    """工作台记录的 IMU 配置（设备、配置频率、佩戴方向备注）。"""
    settings = settings or {}
    rate = settings.get("configured_rate_hz")
    if rate not in (None, ""):
        try:
            rate_int = int(rate)
        except (TypeError, ValueError) as exc:
            raise ValidationError("IMU 配置频率必须是 10/50/100 Hz 或留空") from exc
        if rate_int not in (10, 50, 100):
            raise ValidationError("IMU 配置频率必须是 10/50/100 Hz 或留空")
        rate_val: int | None = rate_int
        rate_source = settings.get("rate_configuration") or "command_sent"
    else:
        rate_val = None
        rate_source = settings.get("rate_configuration") or "unchanged_device_default"
    device = settings.get("device") or {}
    if not isinstance(device, dict):
        raise ValidationError("IMU 设备信息必须是字典")
    return {
        "device": {
            "name": _clean_text(device.get("name", ""), 200),
            "address": _clean_text(device.get("address", ""), 200),
            "notify_uuid": _clean_text(device.get("notify_uuid", ""), 100),
            "write_uuid": _clean_text(device.get("write_uuid", ""), 100) or None,
        },
        "configured_rate_hz": rate_val,
        "rate_configuration": rate_source,
        "wear_orientation_note": _clean_text(settings.get("wear_orientation_note", ""), 500),
        "data_source": settings.get("data_source", "real_device"),
        "mode": settings.get("mode", "real_ble"),
    }


def normalize_distance_ratio(value: Any) -> float:
    ratio = _as_float(value, "距离比例(distance_ratio)")
    for allowed in DISTANCE_RATIOS:
        if abs(ratio - allowed) < 1e-9:
            return allowed
    raise ValidationError("距离比例只能是 0.5、0.75 或 1.0（即 50%、75%、100%）")


def normalize_support_leg(value: Any) -> str:
    text = str(value or "").strip().upper()
    mapping = {"L": "L", "LEFT": "L", "左": "L", "R": "R", "RIGHT": "R", "右": "R"}
    if text not in mapping:
        raise ValidationError("支撑腿/起跳落地腿只能是 L（左）或 R（右）")
    return mapping[text]


def normalize_collection_type(value: Any) -> str:
    text = str(value or "").strip().lower()
    if text not in COLLECTION_TYPES:
        raise ValidationError("采集类型只能是 familiar（熟悉练习）、pilot（预实验）或 formal（正式实验）")
    return text


def normalize_outcomes(outcomes: Iterable[str] | str | None) -> str:
    """规范化试次结果：多项用分号连接；未填为 ''；显式未知为 'unknown'。"""
    if outcomes is None:
        return ""
    if isinstance(outcomes, str):
        items = [p for p in re.split(r"[;,，；]", outcomes) if p.strip()]
    else:
        items = [str(p) for p in outcomes if str(p).strip()]
    result: list[str] = []
    for item in items:
        code = item.strip()
        if code not in OUTCOME_CODES:
            raise ValidationError(
                f"未知的试次结果代码：{code!r}；允许值：{', '.join(OUTCOME_CODES)}"
            )
        if code not in result:
            result.append(code)
    return ";".join(result)


@dataclass
class BlockRequest:
    """创建一组采集时的输入条件。"""

    subject_id: str
    collection_type: str = "formal"
    support_leg: str = "L"
    distance_ratio: float = 0.5
    expected_trials: int = 5
    actual_set_distance_cm: float | None = None
    note: str = ""
    video_settings: dict[str, Any] | None = None
    imu_settings: dict[str, Any] | None = None
    video_enabled: bool = True

    def normalized(self) -> dict[str, Any]:
        ct = normalize_collection_type(self.collection_type)
        leg = normalize_support_leg(self.support_leg)
        ratio = normalize_distance_ratio(self.distance_ratio)
        try:
            expected = int(self.expected_trials)
        except (TypeError, ValueError) as exc:
            raise ValidationError("每组预期次数必须是整数") from exc
        if isinstance(self.expected_trials, bool) or not (1 <= expected <= 50):
            raise ValidationError("每组预期次数应在 1–50 之间")
        actual_set: float | None = None
        if self.actual_set_distance_cm not in (None, ""):
            actual_set = _as_float(self.actual_set_distance_cm, "实际布置距离(actual_set_distance_cm)")
            if not (1.0 <= actual_set <= 300.0):
                raise ValidationError("实际布置距离应在 1–300 cm 之间")
            actual_set = round(actual_set, 2)
        video_enabled = bool(self.video_enabled)
        if ct == "formal" and not video_enabled:
            raise ValidationError("正式实验必须录制视频，不能设置为本组不录像")
        return {
            "subject_id": str(self.subject_id).strip(),
            "collection_type": ct,
            "support_leg": leg,
            "distance_ratio": ratio,
            "expected_trials": expected,
            "actual_set_distance_cm": actual_set,
            "note": _clean_text(self.note, 1000),
            "video_settings": normalize_video_settings(self.video_settings),
            "imu_settings": normalize_imu_settings(self.imu_settings),
            "video_enabled": video_enabled,
        }


def compute_condition(subject: dict[str, Any], request: dict[str, Any]) -> dict[str, Any]:
    """计算腿长、目标距离计算值与实设值等条件快照。"""
    leg = request["support_leg"]
    leg_length = float(subject["left_leg_cm"] if leg == "L" else subject["right_leg_cm"])
    ratio = float(request["distance_ratio"])
    calculated = round(leg_length * ratio, 2)
    actual_set = request.get("actual_set_distance_cm")
    if actual_set is not None:
        target = round(float(actual_set), 2)
        source = "manual_input"
    else:
        target = calculated
        source = "calculated"
    return {
        "support_leg": leg,
        "leg_length_cm": round(leg_length, 2),
        "distance_ratio": ratio,
        "calculated_target_distance_cm": calculated,
        "actual_set_distance_cm": round(float(actual_set), 2) if actual_set is not None else None,
        "target_distance_cm": target,
        "target_distance_source": source,
    }


@dataclass
class PlanConfig:
    """默认正式实验计划：4 人 × 2 腿 × 3 距离 × 10 次 = 240 次（48 组，每组 5 次）。"""

    subjects: tuple[str, ...] = SUGGESTED_SUBJECT_IDS
    support_legs: tuple[str, ...] = SUPPORT_LEGS
    distance_ratios: tuple[float, ...] = DISTANCE_RATIOS
    blocks_per_condition: int = 2
    trials_per_block: int = 5
    collection_type: str = "formal"

    def planned_blocks_per_subject(self) -> int:
        return len(self.support_legs) * len(self.distance_ratios) * self.blocks_per_condition

    def planned_trials_per_subject(self) -> int:
        return self.planned_blocks_per_subject() * self.trials_per_block

    def planned_blocks_total(self) -> int:
        return self.planned_blocks_per_subject() * len(self.subjects)

    def planned_trials_total(self) -> int:
        return self.planned_trials_per_subject() * len(self.subjects)

    def conditions(self) -> list[dict[str, Any]]:
        """每个条件（腿 × 比例）重复 blocks_per_condition 组。"""
        items: list[dict[str, Any]] = []
        for leg in self.support_legs:
            for ratio in self.distance_ratios:
                for group_idx in range(1, self.blocks_per_condition + 1):
                    items.append(
                        {
                            "support_leg": leg,
                            "distance_ratio": ratio,
                            "condition_group": group_idx,
                        }
                    )
        return items

    def suggested_order(self, subject_index: int) -> list[dict[str, Any]]:
        """确定性的平衡条件顺序（不随机、不改变距离），供手动排程参考。

        同一参与者每个条件下有 blocks_per_condition 组；按确定性旋转/交错排列。
        """
        conditions = self.conditions()
        if not conditions:
            return []
        rotation = (subject_index * len(conditions) // max(1, len(self.subjects))) % len(
            conditions
        )
        # 交错各条件的组次，避免同条件连续
        ordered = conditions[rotation:] + conditions[:rotation]
        return ordered
