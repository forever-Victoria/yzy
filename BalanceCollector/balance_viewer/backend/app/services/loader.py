"""读取本地数据目录的存取层。

只读取真实存在的文件；缺失时抛出 FileNotFound，由路由层转换为明确的 404/缺失标记。
"""
from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class BlockInfo:
    block_id: str
    subject_id: str
    collection_type: str | None = None
    available: dict[str, bool] = field(default_factory=dict)
    metadata: dict | None = None


def read_csv(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


class DataStore:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.member2 = self.root / "member2"
        self.formal = self.root / "data" / "formal"

    # ---------- 索引 ----------
    def _source_blocks(self) -> dict[str, Path]:
        out: dict[str, Path] = {}
        if self.formal.exists():
            for meta in self.formal.glob("*/*/metadata.json"):
                out[meta.parent.name] = meta.parent
        return out

    def _member2_blocks(self) -> dict[str, Path]:
        out: dict[str, Path] = {}
        results = self.member2 / "results"
        if results.exists():
            for d in results.iterdir():
                if d.is_dir() and (d / "quality.json").exists():
                    out[d.name] = d
        return out

    def list_blocks(self) -> list[BlockInfo]:
        source = self._source_blocks()
        m2 = self._member2_blocks()
        infos = []
        for block_id in sorted(set(source) | set(m2)):
            main = source.get(block_id)
            result = m2.get(block_id)
            metadata = None
            if main and (main / "metadata.json").exists():
                metadata = read_json(main / "metadata.json")
            subject = block_id.split("_")[0]
            info = BlockInfo(
                block_id=block_id,
                subject_id=subject,
                collection_type=(metadata or {}).get("collection_type"),
                available={
                    "metadata": bool(metadata),
                    "events": bool(main and (main / "events.csv").exists()),
                    "trials": bool(main and (main / "trials.csv").exists()),
                    "imu_raw": bool(main and (main / "imu" / "imu_raw.csv").exists()),
                    "video": bool(main and (main / "video").exists() and any((main / "video").rglob("*.mp4"))),
                    "pos:member2": bool(result),
                    "pose_front": bool(result and (result / "pose_正面.csv").exists()),
                    "pose_side": bool(result and (result / "pose_侧面.csv").exists()),
                    "imu_processed": bool(result and (result / "imu_processed.csv").exists()),
                    "quality": bool(result and (result / "quality.json").exists()),
                    "manual_events": (self.member2 / "manual_events_all.csv").exists(),
                },
                metadata=metadata,
            )
            infos.append(info)
        return infos

    # ---------- 单文件 ----------
    def block_dir(self, block_id: str) -> Path | None:
        p = self._source_blocks().get(block_id)
        if p:
            return p
        m = self._member2_blocks().get(block_id)
        return m

    def member2_dir(self, block_id: str) -> Path:
        return self.member2 / "results" / block_id

    def imu_processed(self, block_id: str) -> list[dict]:
        return read_csv(self.member2_dir(block_id) / "imu_processed.csv")

    def pose(self, block_id: str, view: str = "正面") -> list[dict]:
        name = "正面" if view == "正面" else "侧面"
        return read_csv(self.member2_dir(block_id) / f"pose_{name}.csv")

    def quality(self, block_id: str) -> dict:
        return read_json(self.member2_dir(block_id) / "quality.json")

    def events_all(self) -> list[dict]:
        return read_csv(self.member2 / "manual_events_all.csv")

    def block_events(self, block_id: str) -> list[dict]:
        return [r for r in self.events_all() if r.get("block_id") == block_id]

    def source_events(self, block_id: str) -> list[dict]:
        d = self._source_blocks().get(block_id)
        if not d:
            return []
        return read_csv(d / "events.csv")

    def trials(self, block_id: str) -> list[dict]:
        d = self._source_blocks().get(block_id)
        if not d:
            return []
        return read_csv(d / "trials.csv")

    def metadata(self, block_id: str) -> dict | None:
        d = self._source_blocks().get(block_id)
        if not d:
            return None
        return read_json(d / "metadata.json")
