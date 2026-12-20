"""提取成员二正面姿态数据中的逐试次视觉平衡指标。"""
from __future__ import annotations

import csv
import math
import os
from pathlib import Path


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def number(row: dict, key: str) -> float | None:
    try:
        x = float(row[key])
        return x if math.isfinite(x) else None
    except (KeyError, TypeError, ValueError):
        return None


def rms(values: list[float]) -> float | None:
    if not values:
        return None
    return math.sqrt(sum(x * x for x in values) / len(values))


def trial_features(rows: list[dict], start: float, stable: float, end: float) -> dict:
    valid = [r for r in rows if number(r, "pose_detected") == 1 and
             number(r, "video_s") is not None and start <= number(r, "video_s") <= end]
    dynamic = [r for r in valid if number(r, "video_s") <= stable]
    quiet = [r for r in valid if number(r, "video_s") >= stable]

    def vals(part: list[dict], key: str) -> list[float]:
        return [v for r in part if (v := number(r, key)) is not None]

    hx, hy = vals(valid, "hip_center_x"), vals(valid, "hip_center_y")
    trunk = vals(dynamic, "trunk_angle_deg")
    quiet_trunk = vals(quiet, "trunk_angle_deg")
    quiet_hx, quiet_hy = vals(quiet, "hip_center_x"), vals(quiet, "hip_center_y")

    # 坐标为归一化图像坐标，位移单位是画面宽/高比例，不是厘米。
    hip_path = 0.0
    points = [(number(r, "hip_center_x"), number(r, "hip_center_y")) for r in valid]
    points = [(x, y) for x, y in points if x is not None and y is not None]
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        hip_path += math.hypot(x1 - x0, y1 - y0)

    return {
        "pose_frames_window": len(valid),
        "hip_x_range_norm": round(max(hx) - min(hx), 5) if hx else None,
        "hip_y_range_norm": round(max(hy) - min(hy), 5) if hy else None,
        "hip_path_norm": round(hip_path, 5) if points else None,
        "trunk_range_dynamic_deg": round(max(trunk) - min(trunk), 3) if trunk else None,
        "trunk_rms_dynamic_deg": round(rms(trunk) or 0, 3) if trunk else None,
        "trunk_range_stable_deg": round(max(quiet_trunk) - min(quiet_trunk), 3) if quiet_trunk else None,
        "hip_x_range_stable_norm": round(max(quiet_hx) - min(quiet_hx), 5) if quiet_hx else None,
        "hip_y_range_stable_norm": round(max(quiet_hy) - min(quiet_hy), 5) if quiet_hy else None,
    }


def main() -> int:
    root = Path(os.environ.get("BALANCE_DATA_ROOT", Path(__file__).resolve().parents[1]))
    member2 = root / "member2"
    events_path = member2 / "manual_events_all.csv"
    events = read_csv(events_path)
    grouped: dict[tuple[str, str], list[dict]] = {}
    for row in events:
        grouped.setdefault((row["block_id"], row["trial_id"]), []).append(row)

    results: list[dict] = []
    for block_dir in sorted((member2 / "results").glob("S01_B*")):
        pose_path = block_dir / "pose_正面.csv"
        if not pose_path.exists():
            continue
        poses = read_csv(pose_path)
        for (block_id, trial_id), evs in sorted(grouped.items()):
            if block_id != block_dir.name:
                continue
            by_type = {e["event_type"]: e for e in evs}
            try:
                landing = float(by_type["landing"]["video_s"])
                stable = float(by_type["stable_start"]["video_s"])
                release = float(by_type["release"]["video_s"])
            except (KeyError, TypeError, ValueError):
                results.append({"block_id": block_id, "trial_id": trial_id,
                                "error": "缺少有效 landing/stable_start/release 事件时间"})
                continue
            feats = trial_features(poses, landing, stable, release)
            total_in_window = sum(1 for r in poses if
                                  (number(r, "video_s") or -1) >= landing and
                                  (number(r, "video_s") or -1) <= release)
            feats["pose_detection_rate_trial"] = round(
                feats["pose_frames_window"] / total_in_window, 3) if total_in_window else None
            results.append({"block_id": block_id, "trial_id": trial_id,
                            "event_source": by_type["landing"].get("source", ""),
                            "landing_video_s": landing, "stable_start_video_s": stable,
                            "release_video_s": release, **feats, "error": ""})

    out_dir = root / "member3" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "visual_metrics.csv"
    if results:
        cols = list(dict.fromkeys(k for row in results for k in row))
        with out_path.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=cols)
            writer.writeheader()
            writer.writerows(results)
    print(f"完成 {len(results)} 个试次；视觉指标表：{out_path}")
    print("注意：hip 位移是归一化图像坐标，不能解释为厘米；低姿态识别率试次需谨慎解释。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
