"""阶段 2 本地存储：工作区、组目录、events/trials/metadata/video_manifest/全局索引。"""

from __future__ import annotations

import csv
import json
import os
import re
from pathlib import Path
from typing import Any, Sequence

from . import SCHEMA_VERSION
from .models import COLLECTION_DIR_MAP

EVENT_COLUMNS = [
    "event_id",
    "block_id",
    "trial_id",
    "event_type",
    "monotonic_ns",
    "utc_time",
    "elapsed_s",
    "note",
    "event_class",
]

TRIAL_COLUMNS = [
    "trial_id",
    "block_id",
    "trial_index",
    "support_leg",
    "distance_ratio",
    "target_distance_cm",
    "outcomes",
    "operator_note",
    "trial_state",
    "ready_cue_event_id",
    "ready_cue_monotonic_ns",
    "jump_cue_event_id",
    "jump_cue_monotonic_ns",
    "landing_mark_event_id",
    "landing_mark_monotonic_ns",
    "release_cue_event_id",
    "release_cue_monotonic_ns",
    "trial_end_event_id",
    "trial_end_monotonic_ns",
]

INDEX_COLUMNS = [
    "recording_order",
    "block_id",
    "subject_id",
    "collection_type",
    "support_leg",
    "distance_ratio",
    "target_distance_cm",
    "video_dir",
    "video_start_confirmed",
    "video_stop_confirmed",
    "status",
    "note",
    # 以下为附加列（至少包含上面 12 列）
    "data_source",
    "expected_trials",
    "completed_trials",
    "created_utc",
    "updated_utc",
    "imu_dir",
]

EVENT_CLASSES = ("system", "cue", "operator", "operator_mark", "flow")


def atomic_write_json(path: str | os.PathLike[str], payload: Any) -> None:
    """原子写入 JSON：先写临时文件再替换目标文件。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
        fh.flush()
    os.replace(tmp, target)


def atomic_write_csv(
    path: str | os.PathLike[str],
    columns: Sequence[str],
    rows: Sequence[dict[str, Any]],
) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(columns), extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
        fh.flush()
    os.replace(tmp, target)


def _bool_str(value: Any) -> str:
    return "true" if bool(value) else "false"


def _parse_bool(value: Any) -> bool:
    return str(value).strip().lower() in ("true", "1", "yes")


class BlockStorage:
    """单个组目录的增量文件写入器（events/trials 追加并 flush，JSON 原子替换）。"""

    def __init__(self, block_dir: str | os.PathLike[str], *, existing: bool = False) -> None:
        self.block_dir = Path(block_dir)
        self.events_path = self.block_dir / "events.csv"
        self.trials_path = self.block_dir / "trials.csv"
        self.metadata_path = self.block_dir / "metadata.json"
        self.manifest_path = self.block_dir / "video_manifest.json"
        self._events_file = None
        self._trials_file = None
        self._events_writer = None
        self._trials_writer = None
        self.event_count = 0
        self.trial_count = 0
        self._next_event_seq = 1
        self._open(existing=existing)

    def _open(self, *, existing: bool) -> None:
        if existing:
            if not self.events_path.exists() or not self.trials_path.exists():
                raise FileNotFoundError(f"组目录缺少 events.csv 或 trials.csv：{self.block_dir}")
            events = self.read_events()
            trials = self.read_trials()
            self.event_count = len(events)
            self.trial_count = len(trials)
            max_seq = 0
            for ev in events:
                m = re.match(r"^E(\d+)$", str(ev.get("event_id", "")))
                if m:
                    max_seq = max(max_seq, int(m.group(1)))
            self._next_event_seq = max_seq + 1 if max_seq else self.event_count + 1
            self._events_file = open(self.events_path, "a", encoding="utf-8", newline="")
            self._trials_file = open(self.trials_path, "a", encoding="utf-8", newline="")
        else:
            with open(self.events_path, "x", encoding="utf-8", newline="") as fh:
                csv.writer(fh).writerow(EVENT_COLUMNS)
            with open(self.trials_path, "x", encoding="utf-8", newline="") as fh:
                csv.writer(fh).writerow(TRIAL_COLUMNS)
            self._events_file = open(self.events_path, "a", encoding="utf-8", newline="")
            self._trials_file = open(self.trials_path, "a", encoding="utf-8", newline="")
        self._events_writer = csv.DictWriter(self._events_file, fieldnames=EVENT_COLUMNS)
        self._trials_writer = csv.DictWriter(self._trials_file, fieldnames=TRIAL_COLUMNS)

    def append_event(
        self,
        *,
        block_id: str,
        trial_id: str,
        event_type: str,
        monotonic_ns: int,
        utc_time: str,
        elapsed_s: float,
        note: str = "",
        event_class: str = "system",
    ) -> dict[str, Any]:
        event_id = f"E{self._next_event_seq:04d}"
        self._next_event_seq += 1
        row = {
            "event_id": event_id,
            "block_id": block_id,
            "trial_id": trial_id or "",
            "event_type": event_type,
            "monotonic_ns": int(monotonic_ns),
            "utc_time": utc_time,
            "elapsed_s": f"{elapsed_s:.6f}",
            "note": note,
            "event_class": event_class,
        }
        self._events_writer.writerow(row)
        self._events_file.flush()
        self.event_count += 1
        return row

    def append_trial(self, row: dict[str, Any]) -> dict[str, Any]:
        full = {col: row.get(col, "") for col in TRIAL_COLUMNS}
        self._trials_writer.writerow(full)
        self._trials_file.flush()
        self.trial_count += 1
        return full

    def read_events(self) -> list[dict[str, str]]:
        if not self.events_path.exists():
            return []
        with open(self.events_path, "r", encoding="utf-8", newline="") as fh:
            return list(csv.DictReader(fh))

    def read_trials(self) -> list[dict[str, str]]:
        if not self.trials_path.exists():
            return []
        with open(self.trials_path, "r", encoding="utf-8", newline="") as fh:
            return list(csv.DictReader(fh))

    def load_metadata(self) -> dict[str, Any]:
        return json.loads(self.metadata_path.read_text(encoding="utf-8"))

    def save_metadata(self, metadata: dict[str, Any]) -> None:
        atomic_write_json(self.metadata_path, metadata)

    def load_manifest(self) -> dict[str, Any]:
        return json.loads(self.manifest_path.read_text(encoding="utf-8"))

    def save_manifest(self, manifest: dict[str, Any]) -> None:
        atomic_write_json(self.manifest_path, manifest)

    def close(self) -> None:
        for fh in (self._events_file, self._trials_file):
            if fh is not None and not fh.closed:
                try:
                    fh.flush()
                finally:
                    fh.close()
        self._events_file = None
        self._trials_file = None


class Workspace:
    """一个采集工作区（真实工作区 root=data；模拟工作区 root=data/simulation）。

    - 工作区根目录维护 recording_index.csv（全局拍摄顺序、跨被试/跨组）。
    - 组目录：root/(pilot|formal)/<subject_id>/<block_id>/。
    - 真实工作区与模拟工作区使用各自独立的索引与数据目录，互不混入。
    """

    def __init__(
        self,
        root_dir: str | os.PathLike[str],
        *,
        data_source: str = "real_device",
    ) -> None:
        if data_source not in ("real_device", "simulated"):
            raise ValueError("data_source 只能是 real_device 或 simulated")
        self.root_dir = Path(root_dir)
        self.data_source = data_source
        self.is_simulation = data_source == "simulated"
        self.index_path = self.root_dir / "recording_index.csv"

    @property
    def is_simulation_workspace(self) -> bool:
        return self.is_simulation

    # ------------------------------------------------------------------ 索引
    def _ensure_root(self) -> None:
        self.root_dir.mkdir(parents=True, exist_ok=True)

    def read_index(self) -> list[dict[str, Any]]:
        if not self.index_path.exists():
            return []
        with open(self.index_path, "r", encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            fieldnames = reader.fieldnames or []
            missing = [c for c in INDEX_COLUMNS[:12] if c not in fieldnames]
            if missing:
                raise ValueError(f"recording_index.csv 缺少必要列：{missing}")
            rows = []
            for raw in reader:
                rows.append(self._parse_index_row(raw))
            rows.sort(key=lambda r: r["recording_order"])
            return rows

    def _parse_index_row(self, raw: dict[str, str]) -> dict[str, Any]:
        row: dict[str, Any] = dict(raw)
        row["recording_order"] = int(raw["recording_order"])
        row["distance_ratio"] = float(raw["distance_ratio"])
        row["target_distance_cm"] = float(raw["target_distance_cm"])
        row["video_start_confirmed"] = _parse_bool(raw.get("video_start_confirmed"))
        row["video_stop_confirmed"] = _parse_bool(raw.get("video_stop_confirmed"))
        row["expected_trials"] = int(raw.get("expected_trials") or 0)
        row["completed_trials"] = int(raw.get("completed_trials") or 0)
        return row

    def write_index(self, rows: Sequence[dict[str, Any]]) -> None:
        self._ensure_root()
        out_rows = []
        for row in sorted(rows, key=lambda r: int(r["recording_order"])):
            out_row = {}
            for col in INDEX_COLUMNS:
                val = row.get(col, "")
                if col in ("video_start_confirmed", "video_stop_confirmed"):
                    out_row[col] = _bool_str(val)
                elif val is None:
                    out_row[col] = ""
                else:
                    out_row[col] = val
            out_rows.append(out_row)
        atomic_write_csv(self.index_path, INDEX_COLUMNS, out_rows)

    def next_recording_order(self) -> int:
        rows = self.read_index()
        return (max((int(r["recording_order"]) for r in rows), default=0) + 1)

    def next_block_id(self, subject_id: str) -> str:
        """按被试分配唯一组 ID（Sxx_Bnn），跨 pilot/formal 与重启都不重用。"""
        max_n = 0
        pattern = re.compile(rf"^{re.escape(subject_id)}_B(\d+)$")
        for row in self.read_index():
            m = pattern.match(str(row.get("block_id", "")))
            if m:
                max_n = max(max_n, int(m.group(1)))
        for collection_dir in ("pilot", "formal"):
            subject_dir = self.root_dir / collection_dir / subject_id
            if subject_dir.is_dir():
                for child in subject_dir.iterdir():
                    if child.is_dir():
                        m = pattern.match(child.name)
                        if m:
                            max_n = max(max_n, int(m.group(1)))
        n = max_n + 1
        while True:
            block_id = f"{subject_id}_B{n:02d}"
            if self.find_block_paths(block_id) is None:
                return block_id
            n += 1

    def find_block_paths(self, block_id: str) -> tuple[str, Path] | None:
        """按 block_id 查找 (collection_dir, block_dir)，优先索引再扫描目录。"""
        for row in self.read_index():
            if row.get("block_id") == block_id:
                block_dir = self.root_dir / Path(str(row.get("video_dir", ""))).parent
                if block_dir.is_dir():
                    return str(row.get("collection_type")), block_dir
        for collection_dir in ("pilot", "formal"):
            base = self.root_dir / collection_dir
            if not base.is_dir():
                continue
            for subject_dir in base.iterdir():
                candidate = subject_dir / block_id
                if candidate.is_dir():
                    return collection_dir, candidate
        return None

    def block_dir_for(self, collection_type: str, subject_id: str, block_id: str) -> Path:
        collection_dir = COLLECTION_DIR_MAP.get(collection_type, "formal")
        return self.root_dir / collection_dir / subject_id / block_id

    def upsert_index_row(self, row: dict[str, Any]) -> None:
        rows = self.read_index()
        updated = False
        for idx, existing in enumerate(rows):
            if existing.get("block_id") == row.get("block_id"):
                merged = dict(existing)
                merged.update(row)
                merged["data_source"] = self.data_source
                rows[idx] = merged
                updated = True
                break
        if not updated:
            new_row = dict(row)
            new_row["data_source"] = self.data_source
            rows.append(new_row)
        self.write_index(rows)

    def update_index(self, block_id: str, **fields: Any) -> dict[str, Any]:
        rows = self.read_index()
        for row in rows:
            if row.get("block_id") == block_id:
                row.update(fields)
                row["data_source"] = self.data_source
                self.write_index(rows)
                return row
        raise KeyError(f"recording_index.csv 中不存在组 {block_id}")

    def relative_path(self, path: Path) -> str:
        try:
            return path.resolve().relative_to(self.root_dir.resolve()).as_posix()
        except ValueError:
            return path.as_posix()

    def save_subject_json(
        self,
        collection_type: str,
        subject_info: dict[str, Any],
        *,
        updated_utc: str,
    ) -> Path:
        collection_dir = COLLECTION_DIR_MAP.get(collection_type, "formal")
        subject_dir = self.root_dir / collection_dir / subject_info["subject_id"]
        subject_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": SCHEMA_VERSION,
            "data_source": self.data_source,
            "is_simulation": self.is_simulation,
            "subject_id": subject_info["subject_id"],
            "height_cm": subject_info["height_cm"],
            "left_leg_cm": subject_info["left_leg_cm"],
            "right_leg_cm": subject_info["right_leg_cm"],
            "dominant_leg": subject_info["dominant_leg"],
            "footwear": subject_info["footwear"],
            "notes": subject_info["notes"],
            "updated_utc": updated_utc,
        }
        path = subject_dir / "subject.json"
        atomic_write_json(path, payload)
        return path

    def list_subject_files(self, subject_id: str) -> list[Path]:
        paths = []
        for collection_dir in ("pilot", "formal"):
            candidate = self.root_dir / collection_dir / subject_id / "subject.json"
            if candidate.exists():
                paths.append(candidate)
        return paths
