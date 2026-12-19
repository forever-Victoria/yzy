"""导出：平衡指标汇总为 CSV，供报告使用。"""
from __future__ import annotations

import csv
import io

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from ..services.metrics import block_metrics

router = APIRouter(tags=["exports"])

TRIAL_FIELDS = ["trial_id", "landing_imu_s", "stable_imu_s", "time_to_stable_s", "gyro_peak_deg_s",
                "gyro_auc_deg", "acc_max_dev_g", "stable_gyro_rms", "stable_roll_range",
                "stable_pitch_range", "alarm_imu_s", "lead_time_s", "alarm_before_landing", "error"]


@router.get("/blocks/{block_id}/metrics.csv")
def metrics_csv(block_id: str, request: Request, threshold: float = 3.0):
    store = request.app.state.store
    result = block_metrics(store, block_id, threshold)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=TRIAL_FIELDS, extrasaction="ignore")
    w.writeheader()
    for row in result["trials"]:
        w.writerow(row)
    return StreamingResponse(
        iter([buf.getvalue().encode("utf-8-sig")]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{block_id}_metrics.csv"'},
    )
