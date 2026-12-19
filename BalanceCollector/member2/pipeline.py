"""成员二：视频姿态、IMU预处理及人工锚点同步。"""
from __future__ import annotations
import argparse
import csv
import json
import math
from pathlib import Path
import statistics

LANDMARKS = {"left_shoulder": 11, "right_shoulder": 12, "left_hip": 23, "right_hip": 24,
             "left_knee": 25, "right_knee": 26, "left_ankle": 27, "right_ankle": 28,
             "left_heel": 29, "right_heel": 30, "left_foot": 31, "right_foot": 32}
AXES = ("ax_g", "ay_g", "az_g", "wx_deg_s", "wy_deg_s", "wz_deg_s", "roll_deg", "pitch_deg", "yaw_deg")


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path, records, fields):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(records)


def extract_pose(video, out, step=2):
    import cv2
    import mediapipe as mp
    # MediaPipe 0.10 的 Windows 资源加载器无法定位中文安装路径。
    if any(ord(c) > 127 for c in str(Path(mp.__file__).resolve())):
        import shutil
        import sys
        import tempfile
        target = Path(tempfile.gettempdir()) / "member2_mediapipe_ascii"
        package = target / "mediapipe"
        if not (package / "modules" / "pose_landmark" / "pose_landmark_cpu.binarypb").exists():
            shutil.copytree(Path(mp.__file__).parent, package, dirs_exist_ok=True)
        # solution_base 通过 __file__ 查找资源；无需重复加载二进制扩展。
        from mediapipe.python import solution_base
        solution_base.__file__ = str(package / "python" / "solution_base.py")
    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise ValueError(f"无法打开视频: {video}")
    fps = cap.get(cv2.CAP_PROP_FPS)
    if not math.isfinite(fps) or fps <= 0:
        raise ValueError("视频未提供有效帧率，无法确定逐帧时间")
    count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    records = []
    with mp.solutions.pose.Pose(static_image_mode=False, model_complexity=1,
                                min_detection_confidence=.5, min_tracking_confidence=.5) as pose:
        index = 0
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            if index % step == 0:
                # POS_MSEC 在一些 MP4 解码器中恒为零；使用解码帧序号和视频标称帧率。
                rec = {"frame": index, "video_s": round(index / fps, 6), "pose_detected": 0}
                result = pose.process(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
                if result.pose_landmarks:
                    rec["pose_detected"] = 1
                    for name, i in LANDMARKS.items():
                        p = result.pose_landmarks.landmark[i]
                        rec.update({f"{name}_{axis}": round(getattr(p, axis), 6)
                                    for axis in ("x", "y", "z", "visibility")})
                    for prefix, a, b in (("hip_center", "left_hip", "right_hip"),
                                         ("shoulder_center", "left_shoulder", "right_shoulder")):
                        for axis in ("x", "y"):
                            rec[f"{prefix}_{axis}"] = round((rec[f"{a}_{axis}"] + rec[f"{b}_{axis}"]) / 2, 6)
                    dx = rec["shoulder_center_x"] - rec["hip_center_x"]
                    dy = rec["shoulder_center_y"] - rec["hip_center_y"]
                    rec["trunk_angle_deg"] = round(math.degrees(math.atan2(dx, -dy)), 4)
                records.append(rec)
            index += 1
    cap.release()
    fields = ["frame", "video_s", "pose_detected"] + [f"{n}_{a}" for n in LANDMARKS for a in ("x", "y", "z", "visibility")]
    fields += [f"{n}_{a}" for n in ("hip_center", "shoulder_center") for a in ("x", "y")]
    fields += ["trunk_angle_deg"]
    write_csv(out, records, fields)
    return {"video": str(video), "fps_nominal": fps, "frames_reported": count, "frames_decoded": index,
            "sampled_frames": len(records), "pose_detected_frames": sum(r["pose_detected"] for r in records),
            "sampling_step": step, "time_note": "视频时间=解码帧号/标称帧率；可变帧率视频需另行校验"}


def preprocess_imu(path, out, start_ns):
    raw = rows(path)
    # 按通知时间聚合：同一 BLE 通知中的多帧无法确定各自真实采样时刻。
    groups = {}
    for r in raw:
        t = int(r["receive_monotonic_ns"])
        values = [float(r[a]) for a in AXES]
        if not all(math.isfinite(v) for v in values):
            continue
        groups.setdefault(t, []).append(values)
    result = []
    for t, samples in sorted(groups.items()):
        rec = {"imu_elapsed_s": round((t - start_ns) / 1e9, 6), "receive_monotonic_ns": t,
               "samples_in_notification": len(samples)}
        for i, name in enumerate(AXES):
            rec[name] = round(statistics.mean(s[i] for s in samples), 6)
        rec["acc_norm_g"] = round(math.sqrt(sum(rec[a] ** 2 for a in AXES[:3])), 6)
        rec["gyro_norm_deg_s"] = round(math.sqrt(sum(rec[a] ** 2 for a in AXES[3:6])), 6)
        result.append(rec)
    fields = ["imu_elapsed_s", "receive_monotonic_ns", "samples_in_notification", *AXES,
              "acc_norm_g", "gyro_norm_deg_s"]
    write_csv(out, result, fields)
    gaps = [b["imu_elapsed_s"] - a["imu_elapsed_s"] for a, b in zip(result, result[1:])]
    return {"raw_rows": len(raw), "valid_rows": sum(len(v) for v in groups.values()),
            "unique_receive_times": len(result), "duplicate_receive_times": sum(len(v)-1 for v in groups.values()),
            "max_receive_gap_s": round(max(gaps), 6) if gaps else None,
            "gaps_over_0_5_s": sum(g > .5 for g in gaps),
            "time_note": "聚合的是 BLE 通知接收时刻，非传感器逐帧采样时刻；不跨缺口插值"}


def sync_anchors(path, block, view):
    if not path.exists():
        return None
    anchors = [r for r in rows(path) if r["block_id"] == block and r["view"] == view]
    if len(anchors) < 2:
        return None
    pairs = sorted((float(r["video_s"]), float(r["imu_elapsed_s"])) for r in anchors)
    if len(set(v for v, _ in pairs)) != len(pairs):
        raise ValueError("同步锚点视频时间重复")
    vm = statistics.mean(v for v, _ in pairs)
    im = statistics.mean(i for _, i in pairs)
    denom = sum((v-vm)**2 for v, _ in pairs)
    slope = sum((v-vm)*(i-im) for v, i in pairs) / denom
    intercept = im - slope*vm
    residuals = [i - (intercept + slope*v) for v, i in pairs]
    if slope <= 0:
        raise ValueError("同步锚点时间顺序异常")
    return {"anchor_count": len(pairs), "imu_s_per_video_s": slope, "imu_intercept_s": intercept,
            "max_abs_residual_s": max(abs(x) for x in residuals), "anchors": pairs,
            "mapping": "imu_elapsed_s = imu_intercept_s + imu_s_per_video_s * video_s"}


def run(block, out, step, anchors, ffmpeg="ffmpeg"):
    metadata = json.loads((block / "metadata.json").read_text(encoding="utf-8"))
    bid = metadata["block_id"]
    if metadata.get("is_simulation"):
        raise ValueError("模拟数据不能作为真实姿态提取结果")
    if not (block / "imu" / "imu_raw.csv").exists():
        raise ValueError("缺少 IMU 原始数据")
    if not metadata.get("start") or not metadata["start"].get("monotonic_ns"):
        raise ValueError("缺少 IMU 会话起始单调时间")
    out.mkdir(parents=True, exist_ok=True)
    quality = {"block_id": bid, "data_source": metadata.get("data_source"),
               "imu": preprocess_imu(block / "imu" / "imu_raw.csv", out / "imu_processed.csv",
                                     int(metadata["start"]["monotonic_ns"])), "views": {}}
    for video in sorted((block / "video").rglob("*.mp4")):
        view = video.parent.name
        if view in quality["views"]:
            raise ValueError(f"重复视角 {view}，请先核对视频归档")
        info = extract_pose(video, out / f"pose_{view}.csv", step)
        info["sync"] = None
        quality["views"][view] = info
    quality["event_note"] = "events.csv 中 cue/operator_mark 仅供定位；真实起跳/落地/补偿落脚须由视频人工复核"
    (out / "quality.json").write_text(json.dumps(quality, ensure_ascii=False, indent=2), encoding="utf-8")
    from auto_sync import synchronize_block
    return synchronize_block(block, ffmpeg=ffmpeg, folder=out) if quality["views"] else quality


def main():
    parser = argparse.ArgumentParser(description="成员二运动感知处理：视频姿态与 IMU 数据整理")
    parser.add_argument("block", type=Path, help="包含 metadata.json 的真实采集组目录")
    parser.add_argument("--out", type=Path, help="输出目录；默认在 member2/results/<block_id>")
    parser.add_argument("--step", type=int, default=2, help="每隔多少帧运行一次姿态识别，默认 2")
    parser.add_argument("--anchors", type=Path, default=Path(__file__).with_name("sync_anchors.csv"))
    parser.add_argument("--ffmpeg", default="ffmpeg", help="ffmpeg 可执行文件路径，用于双视频音频自动同步")
    args = parser.parse_args()
    if args.step < 1:
        parser.error("--step 必须 >= 1")
    result = run(args.block, args.out or Path(__file__).resolve().parent / "results" / args.block.name, args.step, args.anchors, args.ffmpeg)
    print(json.dumps({"block_id": result["block_id"], "imu": result["imu"],
                      "views": {v: {"sampled_frames": q["sampled_frames"], "sync": q["sync"]}
                                for v, q in result["views"].items()}}, ensure_ascii=False, indent=2))

if __name__ == "__main__":
    main()
