#!/usr/bin/env python
"""运行阶段 2 模拟采集流程（明确标注为 SIMULATED，输出到 data/simulation/）。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_SRC_DIR = _PROJECT_ROOT / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from balance_collector.simulation_runner import run_demo_simulation  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="BalanceCollector 阶段 2 模拟采集流程（SIMULATED）")
    parser.add_argument(
        "--out",
        default=str(_PROJECT_ROOT / "data" / "simulation"),
        help="模拟工作区根目录，默认 data/simulation（不会写入 data/formal 或 data/pilot）",
    )
    args = parser.parse_args()

    print("=" * 60)
    print("警告：以下运行的是【模拟数据 SIMULATED】，不是真实 IMU 采集！")
    print("模拟工作区（与真实数据完全分开）：", Path(args.out).resolve())
    print("=" * 60)

    results = run_demo_simulation(args.out)

    for block in results["blocks"]:
        print(
            f"- 组 {block['block_id']}（拍摄顺序 {block['recording_order']}，{block['status']}，"
            f"完成 {block['completed_trials']}/{block['expected_trials']} 次）"
        )
        print(f"    imu: {block['imu_dir']}")
        print(f"    video(应为空): {block['video_dir']}")

    print("\n视频目录检查（应为 exists=True, is_empty=True）：")
    for item in results["video_dirs"]:
        print(f"  {item}")

    print("\n正式实验进度（模拟工作区）：")
    formal = results["progress_formal"]
    print(
        f"  计划: {formal['planned']['blocks_total']} 组 / {formal['planned']['trials_total']} 次；"
        f"已完成: {formal['completed']['blocks']} 组 / {formal['completed']['trials']} 次；"
        f"剩余: {formal['remaining']['blocks']} 组 / {formal['remaining']['trials']} 次"
    )
    for sid, subj in formal["subjects"].items():
        if subj["actual_condition_order"]:
            print(f"  {sid} 实际条件顺序: {subj['actual_condition_order']}")
    print("\n预实验进度（模拟工作区）：", json.dumps(results["progress_pilot"]["completed"], ensure_ascii=False))
    print("\n完成：模拟流程数据已保存到", Path(args.out).resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
