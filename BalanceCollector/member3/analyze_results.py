"""汇总成员三的 IMU/视觉结果，按支撑腿和距离比例输出描述统计与图表。"""
from __future__ import annotations

import csv
import json
import os
from pathlib import Path
from statistics import mean, stdev


FEATURES = {
    "imu_time_to_stable_s": "达稳时间 (s)",
    "imu_stable_gyro_rms_deg_s": "稳定期角速度 RMS (°/s)",
    "imu_gyro_peak_deg_s": "落地角速度峰值 (°/s)",
    "vision_hip_path_norm": "髋部路径长度 (归一化)",
    "vision_trunk_range_dynamic_deg": "动态躯干角度范围 (°)",
    "vision_trunk_range_stable_deg": "稳定期躯干角度范围 (°)",
}


def load_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def main() -> int:
    root = Path(os.environ.get("BALANCE_DATA_ROOT", Path(__file__).resolve().parents[1]))
    result_dir = root / "member3" / "results"
    rows = load_csv(result_dir / "combined_modalities.csv")
    groups = []
    for p in sorted((root / "data" / "formal" / "S01").glob("S01_B*/metadata.json")):
        meta = json.loads(p.read_text(encoding="utf-8"))
        groups.append({"block_id": meta["block_id"], "support_leg": meta.get("support_leg", "未知"),
                       "distance_ratio": float(meta.get("distance_ratio", 0)),
                       "distance_pct": f"{float(meta.get('distance_ratio', 0))*100:g}%"})
    cond = {g["block_id"]: g for g in groups}
    for row in rows:
        row.update(cond.get(row["block_id"], {"support_leg": "未知", "distance_ratio": 0, "distance_pct": "未知"}))

    summary = []
    conditions = sorted({(r["support_leg"], r["distance_ratio"], r["distance_pct"]) for r in rows})
    for leg, ratio, pct in conditions:
        subset = [r for r in rows if r["support_leg"] == leg and r["distance_ratio"] == ratio]
        for key, label in FEATURES.items():
            vals = []
            for row in subset:
                try:
                    vals.append(float(row[key]))
                except (ValueError, TypeError, KeyError):
                    pass
            if vals:
                summary.append({"support_leg": leg, "distance_ratio": ratio, "distance": pct,
                                "feature": key, "feature_label": label, "n": len(vals),
                                "mean": round(mean(vals), 4),
                                "sd": round(stdev(vals), 4) if len(vals) > 1 else None,
                                "min": round(min(vals), 4), "max": round(max(vals), 4)})

    summary_path = result_dir / "condition_summary.csv"
    with summary_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(summary[0]) if summary else [])
        w.writeheader(); w.writerows(summary)

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    fig, axes = plt.subplots(2, 2, figsize=(12, 8), constrained_layout=True)
    plot_features = ["imu_time_to_stable_s", "imu_stable_gyro_rms_deg_s",
                     "vision_hip_path_norm", "vision_trunk_range_stable_deg"]
    colors = {"L": "#377eb8", "R": "#e66101"}
    for ax, key in zip(axes.flat, plot_features):
        for leg in sorted({r["support_leg"] for r in rows}):
            xs, ys, es = [], [], []
            for _, ratio, pct in conditions:
                subset = [r for r in rows if r["support_leg"] == leg and r["distance_ratio"] == ratio]
                vals = []
                for row in subset:
                    try: vals.append(float(row[key]))
                    except (ValueError, TypeError): pass
                if vals:
                    xs.append(pct); ys.append(mean(vals)); es.append(stdev(vals) if len(vals) > 1 else 0)
            if xs:
                ax.errorbar(xs, ys, yerr=es, marker="o", capsize=3,
                            color=colors.get(leg, "#777777"), label=f"支撑腿 {leg}")
        ax.set_title(FEATURES[key]); ax.set_xlabel("目标距离 / 腿长"); ax.grid(alpha=.25)
    axes[0, 0].legend()
    fig.suptitle("S01 动态平衡指标：均值 ± 标准差（每条件 10 次）", fontsize=14)
    chart_path = result_dir / "condition_comparison.png"
    fig.savefig(chart_path, dpi=180)
    plt.close(fig)

    positives = [r for r in rows if r.get("compensatory_step_label") == "True"]
    report_path = result_dir / "analysis_notes.md"
    report_path.write_text(
        "# 成员三阶段性分析\n\n"
        f"- 纳入 {len(rows)} 个试次，覆盖被试 S01、左右支撑腿及 50%、75%、100% 腿长距离条件。\n"
        f"- 补偿落脚标签正例 {len(positives)} 个；当前样本不足以可靠评估预测性能，因此不报告准确率、召回率或模型优劣。\n"
        "- `condition_summary.csv` 给出各条件下 6 项 IMU/视觉指标的均值、标准差、范围和样本数。\n"
        "- `condition_comparison.png` 展示达稳时间、稳定期角速度 RMS、髋部路径长度、稳定期躯干角度范围。\n"
        "- 视觉髋部坐标为归一化图像坐标，路径和范围不可换算成厘米；每条件仅来自单一被试，结果为个案描述，不能推广到一般人群。\n"
        "- 事件标签来源包含人工与自动标注；自动标签应按探索性结果解释。\n",
        encoding="utf-8")
    print(f"条件汇总：{summary_path}")
    print(f"比较图表：{chart_path}")
    print(f"报告要点：{report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
