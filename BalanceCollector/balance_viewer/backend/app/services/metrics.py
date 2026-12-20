"""平衡指标计算与补偿落脚早期预警。

指标全部来自成员二的 imu_processed.csv 与 manual_events_all.csv。
说明：
- IMU 时间是 BLE 通知接收时间，不是传感器精确采样时间。
- 事件表 video_s 通过该组 quality.json 的正面对齐参数映射到 IMU 时间：
      imu_elapsed_s = imu_intercept_s + imu_s_per_video_s * video_s
- 除 S01_B01 外的事件为自动标注（source=automatic），不是人工真值。

预警规则（可解释、可复现）：
1. 基线：起跳前 [-1.5 s, -0.3 s] 的安静单腿站立，取角速度合成量的中位数与 MAD。
2. 信号：0.25 s 滑动平均后的角速度合成量，转换为稳健 z 分数。
3. 检测窗口从落地后 0.3 s 开始；发生补偿落脚的试次只检测到落脚前
   `pre_event_margin_s`（默认 0.1 s），未发生补偿落脚的试次检测到落地后
   `recovery_s`（默认 1.5 s）。
4. 首次 z >= 阈值 的时刻记为预警时刻；正例提前量 = 补偿落脚时刻 - 预警时刻。
5. 预警必须早于补偿落脚至少 `pre_event_margin_s` 才算命中；负例窗口内有预警算误报。
"""
from __future__ import annotations

import math
from statistics import mean, pstdev

import numpy as np

EVENT_ORDER = ["takeoff", "landing", "compensatory_step", "stable_start", "release"]


def _float(x):
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def align_events(events: list[dict], quality: dict) -> dict[str, float | None]:
    """把事件视频时间映射到 IMU 时间；对齐不可靠时返回 None 而不是猜测。"""
    sync = ((quality.get("views") or {}).get("正面") or {}).get("sync") or {}
    if not sync.get("reliable"):
        return {k: None for k in EVENT_ORDER}
    a, b = _float(sync.get("imu_intercept_s")), _float(sync.get("imu_s_per_video_s"))
    out: dict[str, float | None] = {}
    for kind in EVENT_ORDER:
        row = next((e for e in events if e.get("event_type") == kind), None)
        v = _float(row.get("video_s")) if row else None
        out[kind] = None if v is None or a is None or b is None else round(a + b * v, 3)
    return out


def has_compensatory_step(events: list[dict]) -> bool | None:
    """事件表中的补偿落脚标签；'none' 表示未标注，返回 None 以区分。"""
    row = next((e for e in events if e.get("event_type") == "compensatory_step"), None)
    if row is None:
        return None
    if str(row.get("frame", "")).strip().lower() in ("none", ""):
        return False
    return True


def _resample(t: np.ndarray, x: np.ndarray, dt: float = 0.01) -> np.ndarray:
    grid = np.arange(t[0], t[-1], dt)
    return grid, np.interp(grid, t, x)


def _rolling_causal(x: np.ndarray, win: int) -> np.ndarray:
    """因果滑动平均；每个时刻只使用当前及过去样本，避免中心窗偷看未来。"""
    if win <= 1 or len(x) < win:
        return np.array([np.mean(x[:i + 1]) for i in range(len(x))])
    sums = np.cumsum(np.insert(x, 0, 0.0))
    out = np.empty_like(x, dtype=float)
    for i in range(len(x)):
        start = max(0, i - win + 1)
        out[i] = (sums[i + 1] - sums[start]) / (i - start + 1)
    return out


def _robust_z(x: np.ndarray, ref: np.ndarray) -> np.ndarray:
    med = np.median(ref)
    mad = np.median(np.abs(ref - med)) * 1.4826
    if mad < 1e-9:
        mad = pstdev(ref) or 1e-9
    return (x - med) / mad


def compute_trial(imu_rows: list[dict], aligned: dict, trial_id: str, comp_label: bool | None,
                  threshold: float = 3.0,
                  baseline_window: float = (-1.5, -0.3),
                  recovery_s: float = 1.5,
                  pre_event_margin_s: float = 0.1) -> dict:
    rows = [r for r in imu_rows if _float(r.get("imu_elapsed_s")) is not None]
    if not rows:
        return {"trial_id": trial_id, "error": "无 IMU 数据"}
    t = np.array([float(r["imu_elapsed_s"]) for r in rows])
    gyro = np.array([_float(r.get("gyro_norm_deg_s")) or 0.0 for r in rows])
    acc = np.array([_float(r.get("acc_norm_g")) or 0.0 for r in rows])
    roll = np.array([_float(r.get("roll_deg")) or 0.0 for r in rows])
    pitch = np.array([_float(r.get("pitch_deg")) or 0.0 for r in rows])

    takeoff = aligned.get("takeoff")
    landing = aligned.get("landing")
    comp_time = aligned.get("compensatory_step")
    stable = aligned.get("stable_start")
    release = aligned.get("release")

    out: dict = {"trial_id": trial_id, "events_imu_s": aligned,
                 "compensatory_step_label": comp_label}
    if landing is None or stable is None:
        out["error"] = "事件对齐不可用（sync unreliable 或事件缺失）"
        return out

    grid, g = _resample(t, gyro)
    _, a_r = _resample(t, acc)
    _, ro = _resample(t, roll)
    _, pi = _resample(t, pitch)

    def gseg(a, b):
        return (grid >= a) & (grid <= b)

    stable_end = min(release or stable + 3.0, stable + 5.0)
    m_stable = gseg(stable, stable_end)
    if m_stable.sum() < 5:
        out["error"] = "稳定阶段数据不足"
        return out

    base = gseg((takeoff or landing - 2.0) + baseline_window[0],
                (takeoff or landing - 2.0) + baseline_window[1])
    if base.sum() < 20:
        base = gseg(stable, stable + 1.0)

    gw = _rolling_causal(g, 25)
    z = _robust_z(gw, gw[base])

    alarm_t = None
    # 跳过落地冲击瞬态。正例必须在补偿落脚前留出安全间隔；
    # 负例使用固定恢复窗口，以便统计误报。没有正例事件时刻则不能评价预测。
    alarm_start = landing + 0.3
    if comp_label is True:
        if comp_time is None:
            out["error"] = "补偿落脚标签为发生，但事件时间缺失，无法评价提前预警"
            return out
        alarm_end = min(landing + recovery_s, comp_time - pre_event_margin_s)
    else:
        alarm_end = landing + recovery_s
    m_alarm = gseg(alarm_start, alarm_end) if alarm_end >= alarm_start else np.zeros_like(grid, dtype=bool)
    idx = np.where(m_alarm & (z >= threshold))[0]
    if len(idx):
        alarm_t = float(grid[idx[0]])

    post = gseg(landing, stable)
    metrics = {
        "landing_imu_s": round(landing, 3),
        "stable_imu_s": round(stable, 3),
        "release_imu_s": None if release is None else round(release, 3),
        "compensatory_step_imu_s": None if comp_time is None else round(comp_time, 3),
        "time_to_stable_s": round(stable - landing, 3),
        "gyro_peak_deg_s": round(float(np.max(g[post])), 2) if post.any() else None,
        "gyro_auc_deg": round(float(np.trapezoid(g[post], grid[post])), 2) if post.any() else None,
        "acc_max_dev_g": round(float(np.max(np.abs(a_r[post] - 1.0))), 3) if post.any() else None,
        "stable_gyro_rms": round(float(np.sqrt(np.mean(g[m_stable] ** 2))), 3),
        "stable_roll_range": round(float(np.ptp(ro[m_stable])), 2),
        "stable_pitch_range": round(float(np.ptp(pi[m_stable])), 2),
        "alarm_imu_s": None if alarm_t is None else round(alarm_t, 3),
        "lead_time_s": (round(comp_time - alarm_t, 3)
                        if alarm_t is not None and comp_label is True and comp_time is not None else None),
        "alarm_before_stable_s": None if alarm_t is None else round(stable - alarm_t, 3),
        "max_z_recovery": round(float(np.max(z[m_alarm])), 2) if m_alarm.any() else None,
    }
    hit = alarm_t is not None
    metrics["outcome"] = ("命中" if hit else "漏报") if comp_label is True else (
        "误报" if hit else "正确未报") if comp_label is False else "无标签"
    out.update(metrics)
    return out


def block_metrics(store, block_id: str, threshold: float = 3.0, recovery_s: float = 1.5,
                  pre_event_margin_s: float = 0.1) -> dict:
    quality = store.quality(block_id)
    imu_rows = store.imu_processed(block_id)
    events = store.block_events(block_id)
    trials = sorted({e["trial_id"] for e in events})
    results = []
    for tid in trials:
        ev = [e for e in events if e["trial_id"] == tid]
        aligned = align_events(ev, quality)
        results.append(compute_trial(imu_rows, aligned, tid, has_compensatory_step(ev),
                                     threshold=threshold, recovery_s=recovery_s,
                                     pre_event_margin_s=pre_event_margin_s))
    valid = [r for r in results if "error" not in r]
    labeled = [r for r in valid if r.get("compensatory_step_label") is not None]
    summary = {
        "block_id": block_id,
        "trials_total": len(results),
        "trials_valid": len(valid),
        "mean_time_to_stable_s": round(mean(r["time_to_stable_s"] for r in valid), 3) if valid else None,
        "mean_stable_gyro_rms": round(mean(r["stable_gyro_rms"] for r in valid), 3) if valid else None,
        "mean_gyro_peak": round(mean(r["gyro_peak_deg_s"] for r in valid), 2) if valid else None,
        "alarms": sum(1 for r in valid if r.get("alarm_imu_s") is not None),
        "mean_lead_time_s": round(mean([r["lead_time_s"] for r in valid if r.get("lead_time_s") is not None]), 3)
        if any(r.get("lead_time_s") is not None for r in valid) else None,
        "compensatory_step_trials": sum(1 for r in labeled if r["compensatory_step_label"]),
        "sync_reliable": bool((((quality.get("views") or {}).get("正面") or {}).get("sync") or {}).get("reliable")),
        "pose_detection_rate": round(
            min(v["pose_detected_frames"] / v["sampled_frames"] for v in quality["views"].values()), 3),
        "max_imu_gap_s": quality["imu"]["max_receive_gap_s"],
        "event_source": sorted({e.get("source") for e in events}),
        "threshold": threshold,
        "recovery_s": recovery_s,
        "pre_event_margin_s": pre_event_margin_s,
    }
    return {"summary": summary, "trials": results}


def block_series(store, block_id: str, channel: str = "gyro_norm_deg_s") -> dict:
    """返回前端绘图用的序列（降采样到不超过 ~2000 点）。"""
    rows = store.imu_processed(block_id)
    t = [float(r["imu_elapsed_s"]) for r in rows]
    y = [_float(r.get(channel)) for r in rows]
    step = max(1, len(t) // 2000)
    return {"block_id": block_id, "channel": channel,
            "t": t[::step], "y": y[::step], "decimation": step, "n": len(t)}
