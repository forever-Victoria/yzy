"""平衡评估可视化系统 - FastAPI 后端入口。

数据来源（可用环境变量 BALANCE_DATA_ROOT 指定根目录）：
  <root>/data/formal/S*/<block_id>/       成员一的原始采集目录（metadata/events/trials/imu/video）
  <root>/member2/results/<block_id>/      成员二的姿态与 IMU 预处理结果
  <root>/member2/manual_events_all.csv   成员二的事件表
所有缺失文件都会被明确标记为缺失，而不是伪造数据。
"""
from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from .routers import blocks, events, exports, member3, metrics, streaming
from .routers.streaming import LiveHub
from .services.loader import DataStore

PROJECT_ROOT = Path(__file__).resolve().parents[2]
FRONTEND_DIR = PROJECT_ROOT / "frontend"


def _default_data_root() -> Path:
    env = os.environ.get("BALANCE_DATA_ROOT")
    if env:
        return Path(env)
    # 在仓库内运行时：balance_viewer 与 member2/、data/ 同级
    if (PROJECT_ROOT.parent / "member2").exists():
        return PROJECT_ROOT.parent
    # 本地开发时队友下载的完整仓库
    repo = PROJECT_ROOT.parent / "yzy-main" / "yzy-main" / "BalanceCollector"
    if (repo / "member2").exists():
        return repo
    local = PROJECT_ROOT / "sample_data"
    if local.exists():
        return local
    return PROJECT_ROOT.parent / "sample_data"


def create_app(data_root: Path | None = None) -> FastAPI:
    root = data_root or _default_data_root()
    app = FastAPI(title="动态平衡评估可视化", version="0.1.0")
    app.state.store = DataStore(root)
    app.state.live_hub = LiveHub()

    for router in (blocks.router, events.router, metrics.router, streaming.router, exports.router,
                   member3.router):
        app.include_router(router, prefix="/api")

    if FRONTEND_DIR.exists():
        app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")
    return app


app = create_app()
