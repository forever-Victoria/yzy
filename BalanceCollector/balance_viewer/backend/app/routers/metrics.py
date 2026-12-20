"""平衡评价指标与补偿落脚预警。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request

from ..services.metrics import block_metrics, block_series

router = APIRouter(tags=["metrics"])


@router.get("/blocks/{block_id}/metrics")
def metrics(block_id: str, request: Request, threshold: float = Query(3.0, gt=0, le=10),
            recovery_s: float = Query(1.5, gt=0, le=5),
            pre_event_margin_s: float = Query(0.1, ge=0, le=2)):
    store = request.app.state.store
    try:
        return block_metrics(store, block_id, threshold, recovery_s, pre_event_margin_s)
    except FileNotFoundError as e:
        raise HTTPException(404, f"缺少数据文件：{e}") from None


@router.get("/blocks/{block_id}/series")
def series(block_id: str, request: Request, channel: str = "gyro_norm_deg_s"):
    store = request.app.state.store
    try:
        return block_series(store, block_id, channel)
    except FileNotFoundError as e:
        raise HTTPException(404, f"缺少数据文件：{e}") from None
