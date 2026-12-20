"""实验列表与单组概览。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

router = APIRouter(tags=["blocks"])


@router.get("/blocks")
def list_blocks(request: Request):
    store = request.app.state.store
    return [
        {
            "block_id": b.block_id,
            "subject_id": b.subject_id,
            "collection_type": b.collection_type,
            "available": b.available,
        }
        for b in store.list_blocks()
    ]


@router.get("/blocks/{block_id}")
def block_detail(block_id: str, request: Request):
    store = request.app.state.store
    ids = {b.block_id for b in store.list_blocks()}
    if block_id not in ids:
        raise HTTPException(404, f"不存在的组 {block_id}")
    meta = store.metadata(block_id)
    quality = store.quality(block_id) if (store.member2_dir(block_id) / "quality.json").exists() else None
    return {
        "block_id": block_id,
        "metadata": meta,
        "quality": quality,
        "trials": store.trials(block_id),
        "source_events": store.source_events(block_id),
        "member2_events": store.block_events(block_id),
        "member3": store.member3_block_rows(block_id),
    }


@router.get("/subjects")
def subjects(request: Request):
    store = request.app.state.store
    out: dict[str, list[str]] = {}
    for b in store.list_blocks():
        out.setdefault(b.subject_id, []).append(b.block_id)
    return out


@router.get("/blocks/{block_id}/video")
def video_list(block_id: str, request: Request):
    store = request.app.state.store
    d = store.block_dir(block_id)
    if not d or not (d / "video").exists():
        return []
    return [{"view": p.parent.name, "name": p.name,
             "url": f"/api/blocks/{block_id}/video/{p.parent.name}/{p.name}"}
            for p in sorted((d / "video").rglob("*.mp4"))]


@router.get("/blocks/{block_id}/video/{view}/{name}")
def video_file(block_id: str, view: str, name: str, request: Request):
    from fastapi.responses import FileResponse
    store = request.app.state.store
    d = store.block_dir(block_id)
    path = (d / "video" / view / name).resolve() if d else None
    if not path or not path.is_file() or (d / "video").resolve() not in path.parents or path.suffix != ".mp4":
        raise HTTPException(404, "视频不存在")
    return FileResponse(path, media_type="video/mp4")
