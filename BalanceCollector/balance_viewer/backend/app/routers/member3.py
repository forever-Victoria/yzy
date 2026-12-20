"""成员三分析结果：只读成员三产出的表格与说明，不做二次加工。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

router = APIRouter(tags=["member3"])


@router.get("/member3/availability")
def availability(request: Request):
    store = request.app.state.store
    return {"root": str(store.member3), "tables": store.member3_available(),
            "notes": store.member3_notes()}


@router.get("/member3/{table}")
def table(table: str, request: Request):
    store = request.app.state.store
    try:
        return {"table": table, "rows": store.member3_table(table)}
    except FileNotFoundError as e:
        raise HTTPException(404, str(e)) from None


@router.get("/blocks/{block_id}/member3")
def block_member3(block_id: str, request: Request):
    """该组的成员三逐试次结果（IMU 指标、视觉特征、融合特征、模态分数）。"""
    store = request.app.state.store
    rows = store.member3_block_rows(block_id)
    if not rows:
        raise HTTPException(404, "该组没有成员三结果（member3/results 缺失或未包含此组）")
    return {"block_id": block_id, **rows}
