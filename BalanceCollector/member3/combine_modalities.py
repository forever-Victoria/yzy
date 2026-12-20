"""按试次合并成员三的 IMU 与视觉指标，供模态对比和成员四接入。"""
from __future__ import annotations

import csv
import os
from pathlib import Path


def load(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def main() -> int:
    root = Path(os.environ.get("BALANCE_DATA_ROOT", Path(__file__).resolve().parents[1]))
    result_dir = root / "member3" / "results"
    imu_file = result_dir / "per_trial_metrics.csv"
    vision_file = result_dir / "visual_metrics.csv"
    if not imu_file.exists() or not vision_file.exists():
        raise SystemExit("请先运行 run_analysis.py 和 run_vision_analysis.py")

    vision = {(r["block_id"], r["trial_id"]): r for r in load(vision_file)}
    merged: list[dict] = []
    for im in load(imu_file):
        key = (im["block_id"], im["trial_id"])
        vi = vision.get(key, {})
        row = {
            "block_id": im.get("block_id"),
            "trial_id": im.get("trial_id"),
            "event_source": im.get("event_source"),
            "compensatory_step_label": im.get("compensatory_step_label"),
            "imu_time_to_stable_s": im.get("time_to_stable_s"),
            "imu_gyro_peak_deg_s": im.get("gyro_peak_deg_s"),
            "imu_gyro_auc_deg": im.get("gyro_auc_deg"),
            "imu_acc_max_dev_g": im.get("acc_max_dev_g"),
            "imu_stable_gyro_rms_deg_s": im.get("stable_gyro_rms"),
            "imu_stable_roll_range_deg": im.get("stable_roll_range_deg"),
            "imu_stable_pitch_range_deg": im.get("stable_pitch_range_deg"),
            "imu_alarm_time_s": im.get("alarm_imu_s"),
            "imu_lead_time_s": im.get("lead_time_s"),
            "imu_outcome": im.get("outcome"),
            "vision_hip_x_range_norm": vi.get("hip_x_range_norm"),
            "vision_hip_y_range_norm": vi.get("hip_y_range_norm"),
            "vision_hip_path_norm": vi.get("hip_path_norm"),
            "vision_trunk_range_dynamic_deg": vi.get("trunk_range_dynamic_deg"),
            "vision_trunk_rms_dynamic_deg": vi.get("trunk_rms_dynamic_deg"),
            "vision_trunk_range_stable_deg": vi.get("trunk_range_stable_deg"),
            "vision_hip_x_range_stable_norm": vi.get("hip_x_range_stable_norm"),
            "vision_hip_y_range_stable_norm": vi.get("hip_y_range_stable_norm"),
            "vision_pose_detection_rate": vi.get("pose_detection_rate_trial"),
            "vision_error": vi.get("error", ""),
        }
        merged.append(row)

    out = result_dir / "combined_modalities.csv"
    with out.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(merged[0]) if merged else [])
        writer.writeheader()
        writer.writerows(merged)
    positives = sum(r["compensatory_step_label"] == "True" for r in merged)
    print(f"合并完成：{len(merged)} 个试次，补偿落脚正例 {positives} 个")
    print(f"结果：{out}")
    print("说明：目前正例数量不足以可靠比较预测准确率；此表先用于特征检查和课程报告分析。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
