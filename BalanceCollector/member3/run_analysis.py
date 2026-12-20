"""批量运行成员三的动态平衡指标分析。

从 BalanceCollector 根目录读取 member2/results 和 manual_events_all.csv，
调用 balance_viewer 的 metrics.py，输出每试次指标表与每组汇总表。
不会修改输入数据。

运行（PowerShell）：
  $env:BALANCE_DATA_ROOT = 'D:\\yzy-main\\yzy-main\\BalanceCollector'
  & 'C:\\Users\\66233\\AppData\\Local\\Programs\\Python\\Python313\\python.exe' `
    'D:\\yzy-main\\yzy-main\\BalanceCollector\\member3\\run_analysis.py'
"""
from __future__ import annotations

import csv
import os
import sys
from pathlib import Path


def main() -> int:
    root = Path(os.environ.get("BALANCE_DATA_ROOT", Path(__file__).resolve().parents[1]))
    backend = root / "balance_viewer" / "backend"
    if not backend.is_dir():
        raise SystemExit(f"找不到后端目录：{backend}；请设置 BALANCE_DATA_ROOT")
    sys.path.insert(0, str(backend))

    from app.services.loader import DataStore  # noqa: PLC0415
    from app.services.metrics import block_metrics  # noqa: PLC0415

    store = DataStore(root)
    blocks = [b for b in store.list_blocks() if b.block_id.startswith("S01_B")]
    if not blocks:
        raise SystemExit(f"在 {root} 没找到 S01_B* 数据组")

    out_dir = root / "member3" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    trial_path = out_dir / "per_trial_metrics.csv"
    summary_path = out_dir / "block_summary.csv"

    trial_rows: list[dict] = []
    summary_rows: list[dict] = []
    for block in blocks:
        result = block_metrics(store, block.block_id)
        source_by_trial: dict[str, str] = {}
        for event in store.block_events(block.block_id):
            source_by_trial.setdefault(event.get("trial_id", ""), event.get("source", ""))

        for trial in result["trials"]:
            trial_rows.append({
                "block_id": block.block_id,
                "trial_id": trial.get("trial_id"),
                "event_source": source_by_trial.get(trial.get("trial_id", ""), ""),
                "compensatory_step_label": trial.get("compensatory_step_label"),
                "takeoff_imu_s": (trial.get("events_imu_s") or {}).get("takeoff"),
                "landing_imu_s": trial.get("landing_imu_s"),
                "compensatory_step_imu_s": trial.get("compensatory_step_imu_s"),
                "time_to_stable_s": trial.get("time_to_stable_s"),
                "gyro_peak_deg_s": trial.get("gyro_peak_deg_s"),
                "gyro_auc_deg": trial.get("gyro_auc_deg"),
                "acc_max_dev_g": trial.get("acc_max_dev_g"),
                "stable_gyro_rms": trial.get("stable_gyro_rms"),
                "stable_roll_range_deg": trial.get("stable_roll_range"),
                "stable_pitch_range_deg": trial.get("stable_pitch_range"),
                "alarm_imu_s": trial.get("alarm_imu_s"),
                "lead_time_s": trial.get("lead_time_s"),
                "outcome": trial.get("outcome"),
                "error": trial.get("error", ""),
            })

        summary = result["summary"]
        summary_rows.append({"block_id": block.block_id, **summary})
        print(f"完成 {block.block_id}: {summary['trials_valid']}/{summary['trials_total']} 个有效试次")

    def write_csv(path: Path, rows: list[dict]) -> None:
        if not rows:
            return
        columns: list[str] = []
        for row in rows:
            for key in row:
                if key not in columns:
                    columns.append(key)
        with path.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)

    write_csv(trial_path, trial_rows)
    write_csv(summary_path, summary_rows)
    print(f"每试次结果：{trial_path}")
    print(f"每组汇总：{summary_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
