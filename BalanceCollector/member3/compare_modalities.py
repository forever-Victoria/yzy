"""IMU、视觉与融合特征的探索性描述比较（非预测准确率评估）。"""
from __future__ import annotations

import csv
import json
import math
import os
from pathlib import Path
from statistics import mean, pstdev, stdev

IMU_FEATURES = ["imu_time_to_stable_s", "imu_stable_gyro_rms_deg_s",
                "imu_gyro_peak_deg_s", "imu_acc_max_dev_g"]
VISION_FEATURES = ["vision_hip_path_norm", "vision_trunk_range_dynamic_deg",
                   "vision_trunk_range_stable_deg"]


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path: Path, rows: list[dict]) -> None:
    if not rows:
        return
    cols = list(dict.fromkeys(k for row in rows for k in row))
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)


def num(v: str) -> float | None:
    try:
        x = float(v)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def main() -> int:
    root = Path(os.environ.get("BALANCE_DATA_ROOT", Path(__file__).resolve().parents[1]))
    out_dir = root / "member3" / "results"
    rows = read_csv(out_dir / "combined_modalities.csv")
    metas = {}
    for p in (root / "data" / "formal" / "S01").glob("S01_B*/metadata.json"):
        m = json.loads(p.read_text(encoding="utf-8"))
        metas[m["block_id"]] = (m.get("support_leg", "未知"), float(m.get("distance_ratio", 0)))

    # 每项特征在 60 个试次中转为 z 分数；这些特征均按“越大越不稳定”解释。
    stats = {}
    for key in IMU_FEATURES + VISION_FEATURES:
        vals = [x for r in rows if (x := num(r.get(key, ""))) is not None]
        mu = mean(vals) if vals else 0.0
        sd = stdev(vals) if len(vals) > 1 else 0.0
        stats[key] = (mu, sd)

    scored = []
    for row in rows:
        imu_z, vis_z = [], []
        for key, bucket in [(k, imu_z) for k in IMU_FEATURES] + [(k, vis_z) for k in VISION_FEATURES]:
            x = num(row.get(key, ""))
            mu, sd = stats[key]
            if x is not None and sd > 1e-12:
                bucket.append((x - mu) / sd)
        leg, ratio = metas.get(row["block_id"], ("未知", 0))
        imu_score = mean(imu_z) if imu_z else None
        vis_score = mean(vis_z) if vis_z else None
        fusion_score = mean([x for x in (imu_score, vis_score) if x is not None]) or None
        scored.append({"block_id": row["block_id"], "trial_id": row["trial_id"],
                       "support_leg": leg, "distance_ratio": ratio,
                       "compensatory_step_label": row.get("compensatory_step_label"),
                       "event_source": row.get("event_source"),
                       "imu_instability_z": round(imu_score, 4) if imu_score is not None else None,
                       "vision_instability_z": round(vis_score, 4) if vis_score is not None else None,
                       "fusion_instability_z": round(fusion_score, 4) if fusion_score is not None else None,
                       "imu_features_used": len(imu_z), "vision_features_used": len(vis_z)})

    grouped = []
    conds = sorted({(r["support_leg"], r["distance_ratio"]) for r in scored})
    for leg, ratio in conds:
        part = [r for r in scored if r["support_leg"] == leg and r["distance_ratio"] == ratio]
        for mode, key in [("仅IMU", "imu_instability_z"), ("仅视觉", "vision_instability_z"),
                          ("IMU+视觉融合", "fusion_instability_z")]:
            vals = [float(r[key]) for r in part if r[key] not in (None, "")]
            if vals:
                grouped.append({"support_leg": leg, "distance_ratio": ratio,
                                "distance": f"{ratio*100:g}%", "method": mode, "n": len(vals),
                                "mean_instability_z": round(mean(vals), 4),
                                "sd": round(stdev(vals), 4) if len(vals) > 1 else None})

    write_csv(out_dir / "modality_scores.csv", scored)
    write_csv(out_dir / "modality_comparison.csv", grouped)

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    fig, ax = plt.subplots(figsize=(9, 5), constrained_layout=True)
    methods = [("仅IMU", "imu_instability_z", "#377eb8"),
               ("仅视觉", "vision_instability_z", "#e66101"),
               ("IMU+视觉融合", "fusion_instability_z", "#4daf4a")]
    distances = sorted({r["distance_ratio"] for r in scored})
    for label, key, color in methods:
        means = []
        for ratio in distances:
            vals = [float(r[key]) for r in scored if r["distance_ratio"] == ratio and r[key] is not None]
            means.append(mean(vals) if vals else float("nan"))
        ax.plot([f"{d*100:g}%" for d in distances], means, marker="o", label=label, color=color)
    ax.axhline(0, color="#777", lw=.8, alpha=.5)
    ax.set_xlabel("目標距離 / 腿長"); ax.set_ylabel("平均不穩定特徵 z 分數（相對本樣本）")
    ax.set_title("IMU、視覺與融合特徵的探索性比較（S01）")
    ax.grid(alpha=.25); ax.legend()
    chart = out_dir / "modality_comparison.png"
    fig.savefig(chart, dpi=180); plt.close(fig)

    note = out_dir / "modality_comparison_notes.md"
    note.write_text(
        "# 感知模態探索性比較\n\n"
        "各指標先在本批 60 個試次內標準化為 z 分數，再分別對 IMU 特徵、視覺特徵取平均；融合分數為兩種模態分數的平均。\n\n"
        "這是描述性特徵比較，不是經真值驗證的分類模型。分數代表相對於本樣本的特徵高低，不能解讀為臨床風險或泛化性能。\n\n"
        "補償落腳只有 1 個正例，且事件主要為自動標註，因此不報告命中率、AUC 或模態預測優劣。各條件每格約 10 次且全為 S01，結論僅適用於本次个案数据。\n",
        encoding="utf-8")
    print(f"模态分数：{out_dir / 'modality_scores.csv'}")
    print(f"条件比较：{out_dir / 'modality_comparison.csv'}")
    print(f"比较图：{chart}")
    print(f"方法说明：{note}")
    print(f"预测正例数：{sum(r['compensatory_step_label'] == 'True' for r in scored)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
