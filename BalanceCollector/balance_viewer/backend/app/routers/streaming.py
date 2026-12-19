"""实时/回放数据流（WebSocket）。

两种模式：
- replay：按试次回放已保存的 IMU 序列（答辩演示的稳妥模式）
- live：订阅外部实时数据源（IMU 通过 BLE 推送时由采集程序 POST 进来）
"""
from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Query, Request, WebSocket, WebSocketDisconnect

router = APIRouter(tags=["streaming"])


@router.websocket("/ws/replay/{block_id}")
async def replay(ws: WebSocket, block_id: str, speed: float = Query(1.0, gt=0, le=10),
                 channel: str = Query("gyro_norm_deg_s"),
                 start: float | None = None, end: float | None = None):
    """按原始时间间隔回放（不是固定间隔），保留真实节奏。"""
    await ws.accept()
    store = ws.app.state.store
    try:
        rows = store.imu_processed(block_id)
    except FileNotFoundError:
        await ws.send_text(json.dumps({"error": "该组没有 IMU 预处理数据"}, ensure_ascii=False))
        await ws.close()
        return
    rows = [r for r in rows
            if (start is None or float(r["imu_elapsed_s"]) >= start)
            and (end is None or float(r["imu_elapsed_s"]) <= end)]
    try:
        prev_t = None
        for r in rows:
            t = float(r["imu_elapsed_s"])
            if prev_t is not None and speed > 0:
                await asyncio.sleep(min(1.0, (t - prev_t) / speed))
            prev_t = t
            await ws.send_text(json.dumps({
                "t": t,
                "y": float(r[channel]) if r.get(channel) not in ("", None) else None,
                "roll": r.get("roll_deg"), "pitch": r.get("pitch_deg"), "yaw": r.get("yaw_deg"),
            }))
        await ws.send_text(json.dumps({"done": True}))
    except WebSocketDisconnect:
        return


class LiveHub:
    """保存最新的实时帧，供多个浏览器页面同时读取。"""

    def __init__(self) -> None:
        self.latest: dict | None = None
        self.buffer: list[dict] = []
        self.waiters: list[asyncio.Queue] = []

    def push(self, frame: dict) -> None:
        self.latest = frame
        self.buffer.append(frame)
        if len(self.buffer) > 20000:
            del self.buffer[:5000]
        for q in list(self.waiters):
            q.put_nowait(frame)

    def clear(self) -> None:
        self.latest = None
        self.buffer.clear()


@router.websocket("/ws/live")
async def live(ws: WebSocket):
    await ws.accept()
    hub: LiveHub = ws.app.state.live_hub
    q: asyncio.Queue = asyncio.Queue()
    hub.waiters.append(q)
    try:
        if hub.latest:
            await ws.send_text(json.dumps({"snapshot": hub.latest}, ensure_ascii=False))
        while True:
            frame = await q.get()
            await ws.send_text(json.dumps(frame, ensure_ascii=False))
    except WebSocketDisconnect:
        pass
    finally:
        hub.waiters.remove(q)


@router.post("/live/frame")
async def push_frame(frame: dict, request: Request):
    """采集程序（成员一的 IMU 客户端）把实时帧 POST 进来，前端通过 /ws/live 订阅。"""
    hub: LiveHub = request.app.state.live_hub
    hub.push(frame)
    return {"ok": True, "buffered": len(hub.buffer)}


@router.post("/live/reset")
async def reset_live(request: Request):
    hub: LiveHub = request.app.state.live_hub
    hub.clear()
    return {"ok": True}
