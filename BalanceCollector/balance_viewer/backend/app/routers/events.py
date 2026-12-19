"""事件与逐帧数据。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request

from ..services.metrics import align_events

router = APIRouter(tags=["events"])


@router.get("/blocks/{block_id}/events")
def events(block_id: str, request: Request):
    store = request.app.state.store
    try:
        quality = store.quality(block_id)
    except FileNotFoundError:
        raise HTTPException(404, "该组没有成员二质量报告") from None
    rows = store.block_events(block_id)
    by_trial: dict[str, list[dict]] = {}
    for r in rows:
        by_trial.setdefault(r["trial_id"], []).append(r)
    aligned = {tid: align_events(ev, quality) for tid, ev in by_trial.items()}
    return {"block_id": block_id, "events": rows, "aligned_imu_s": aligned}


@router.get("/blocks/{block_id}/imu")
def imu(block_id: str, request: Request,
        channel: str = Query("gyro_norm_deg_s"),
        start: float | None = None, end: float | None = None,
        max_points: int = Query(3000, le=20000)):
    store = request.app.state.store
    try:
        rows = store.imu_processed(block_id)
    except FileNotFoundError:
        raise HTTPException(404, "该组没有 IMU 预处理数据") from None
    if start is not None or end is not None:
        rows = [r for r in rows
                if (start is None or float(r["imu_elapsed_s"]) >= start)
                and (end is None or float(r["imu_elapsed_s"]) <= end)]
    step = max(1, len(rows) // max_points)
    rows = rows[::step]
    channels = [c for c in rows[0].keys() if c not in ("imu_elapsed_s", "receive_monotonic_ns")] if rows else []
    return {
        "block_id": block_id, "channel": channel, "decimation": step,
        "available_channels": channels,
        "t": [float(r["imu_elapsed_s"]) for r in rows],
        "y": [float(r[channel]) if r.get(channel) not in ("", None) else None for r in rows],
    }


@router.get("/blocks/{block_id}/pose")
def pose(block_id: str, request: Request, view: str = Query("正面", pattern="^(正面|侧面)$"),
         max_points: int = Query(3000, le=20000)):
    store = request.app.state.store
    try:
        rows = store.pose(block_id, view)
    except FileNotFoundError:
        raise HTTPException(404, f"该组没有 {view} 姿态数据") from None
    step = max(1, len(rows) // max_points)
    rows = rows[::step]
    keep = [c for c in rows[0] if c.endswith(("_x", "_y")) or c in ("frame", "video_s", "pose_detected",
                                                                   "trunk_angle_deg", "aligned_imu_elapsed_s")]
    return {"block_id": block_id, "view": view, "decimation": step,
            "columns": keep, "rows": [{k: r.get(k) for k in keep} for r in rows]}


@router.get("/blocks/{block_id}/pose/frame")
def pose_frame(block_id: str, request: Request, frame: int, view: str = Query("正面", pattern="^(正面|侧面)$")):
    store = request.app.state.store
    try:
        rows = store.pose(block_id, view)
    except FileNotFoundError:
        raise HTTPException(404, f"该组没有 {view} 姿态数据") from None
    row = next((r for r in rows if int(r["frame"]) == frame), None)
    if row is None:
        raise HTTPException(404, f"帧 {frame} 不存在")
    return row
