"""阶段 1 命令行调试工具：扫描、查看 GATT、采集并保存 IMU 原始数据。"""

from __future__ import annotations

import argparse
import asyncio
import signal
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from . import __version__
from .commands import (
    SAVE_COMMAND,
    UNLOCK_COMMAND,
    build_set_rate_command,
)
from .imu_client import (
    CharacteristicSelectionError,
    IMUConnection,
    scan_devices,
)
from .session import AcquisitionSession, utc_now_iso
from .storage import CaptureStore

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATA_DIR = PROJECT_ROOT / "data" / "imu_test"


# --------------------------------------------------------------------- 工具函数
def _join_hex(data: bytes) -> str:
    return " ".join(f"{b:02X}" for b in data)


def _prepare_output_dir(out_arg: str | None) -> Path:
    """确定新的输出目录，绝不覆盖已有目录。"""
    if out_arg is not None:
        path = Path(out_arg).expanduser()
        if path.exists():
            raise FileExistsError(f"输出路径已存在，为避免覆盖请更换目录：{path}")
        return path
    DEFAULT_DATA_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    candidate = DEFAULT_DATA_DIR / stamp
    suffix = 2
    while candidate.exists():
        candidate = DEFAULT_DATA_DIR / f"{stamp}_{suffix:02d}"
        suffix += 1
    return candidate


def _print_services(conn: IMUConnection) -> None:
    print("GATT 服务与 characteristic 枚举结果（UUID 以实机枚举为准）：")
    if not conn.services_info:
        print("  （未枚举到任何服务）")
        return
    for s_idx, service in enumerate(conn.services_info, 1):
        desc = f" ({service['description']})" if service.get("description") else ""
        print(f"  [服务 {s_idx}] {service['uuid']}{desc}")
        if not service["characteristics"]:
            print("      （无 characteristic）")
        for char in service["characteristics"]:
            props = char["properties"]
            tags: list[str] = []
            if "notify" in props or "indicate" in props:
                tags.append("notify候选")
            if "write" in props or "write-without-response" in props:
                tags.append("write候选")
            tag_text = f"  <-- {', '.join(tags)}" if tags else ""
            cdesc = f" ({char['description']})" if char.get("description") else ""
            print(f"      - {char['uuid']} [{', '.join(props)}]{cdesc}{tag_text}")


def _format_snapshot(snap: dict[str, Any]) -> str:
    status_text = "已连接" if snap["connected"] else "已断开"
    rate = snap["current_sample_rate_hz"]
    rate_text = f"{rate:.2f} Hz" if rate is not None else "计算中"
    lines = [
        f"[{snap['elapsed_s']:7.2f} s] 连接:{status_text} | 通知:{snap['notification_count']} | "
        f"有效样本:{snap['sample_count']} | 解析异常:{snap['anomaly_count']} | "
        f"寄存器帧:{snap['register_frame_count']} | 实测样本率:{rate_text}"
    ]
    sample = snap.get("latest_sample")
    if sample is None:
        lines.append("  尚未收到有效运动样本（0x55 0x61）。")
    else:
        lines.append(
            f"  加速度(g): X={sample.ax_g:+.3f} Y={sample.ay_g:+.3f} Z={sample.az_g:+.3f} "
            f"|a|={sample.acceleration_norm_g():.3f}"
        )
        lines.append(
            f"  角速度(deg/s): X={sample.wx_deg_s:+.2f} Y={sample.wy_deg_s:+.2f} "
            f"Z={sample.wz_deg_s:+.2f}"
        )
        lines.append(
            f"  角度(deg): Roll={sample.roll_deg:+.2f} Pitch={sample.pitch_deg:+.2f} "
            f"Yaw={sample.yaw_deg:+.2f}"
        )
    return "\n".join(lines)


def _prompt_char_choice(candidates: list[Any], label: str) -> Any | None:
    print(f"存在多个 {label} 候选，请选择：")
    for idx, char in enumerate(candidates, 1):
        print(f"  {idx}. {char.uuid} [{', '.join(char.properties)}]")
    raw = input("请输入序号：").strip()
    if raw.isdigit() and 1 <= int(raw) <= len(candidates):
        return candidates[int(raw) - 1]
    return None


def _print_final_summary(payload: dict[str, Any], out_dir: Path, exit_note: str = "") -> None:
    status = payload.get("status")
    rate_cfg = payload.get("rate_configuration", {})
    configured = rate_cfg.get("configured_rate_hz")
    if configured is None:
        cfg_text = "未修改设备配置（协议默认 10Hz；本工具未读取确认）"
    else:
        cfg_text = f"已发送指令请求 {configured} Hz（实际以实测速率与设置指令记录为准）"
    measured = payload.get("measured", {})
    counts = payload.get("counts", {})

    def _fmt(value: Any, unit: str = "", digits: int = 3) -> str:
        if value is None:
            return "无"
        if isinstance(value, (int, float)):
            return f"{value:.{digits}f}{unit}"
        return f"{value}{unit}"

    gaps = measured.get("long_notification_gaps") or []
    print("")
    print("========== 采集结束 ==========")
    if exit_note:
        print(f"说明: {exit_note}")
    print(f"状态: {status}")
    print(f"输出目录: {out_dir}")
    device = payload.get("device", {})
    if device:
        print(
            f"设备: {device.get('name') or '(未知名称)'}  地址/标识: {device.get('address')}  "
            f"notify: {device.get('notify_uuid')}"
        )
    print(f"速率配置: {cfg_text}")
    print(f"采集时长: {_fmt(payload.get('duration_s'), ' s', 3)}")
    print(
        f"通知数: {counts.get('notifications', 0)} | 有效样本: {counts.get('valid_samples', 0)} | "
        f"寄存器回读帧: {counts.get('register_frames', 0)} | 解析异常: {counts.get('parse_anomalies', 0)} | "
        f"断连记录: {len(payload.get('disconnects') or [])}"
    )
    print(
        f"实测有效样本速率: {_fmt(measured.get('average_valid_sample_rate_hz'), ' Hz', 3)} | "
        f"平均样本间隔: {_fmt(measured.get('average_valid_sample_interval_ms'), ' ms', 3)} | "
        f"最大样本间隔: {_fmt(measured.get('max_valid_sample_gap_s'), ' s', 3)} | "
        f"最大通知间隔: {_fmt(measured.get('max_notification_gap_s'), ' s', 3)}"
    )
    print(f"超过 {measured.get('long_notification_gaps_threshold_s')} s 的长通知间隔: {len(gaps)} 次")
    print(f"解析异常总数: {counts.get('parse_anomalies', 0)}（详情见 quality_log.json 的 parse_anomalies）")
    print("文件:")
    print(f"  {out_dir / 'imu_raw.csv'}（{counts.get('sample_rows_written', 0)} 行数据）")
    print(f"  {out_dir / 'imu_notifications.csv'}（{counts.get('notification_rows_written', 0)} 行数据）")
    print(f"  {out_dir / 'quality_log.json'}")
    print(
        "提示: 实测速率为电脑端接收时间统计，不等于传感器真实采样时刻；"
        "协议无样本序号，不能计算精确丢包率。"
    )


# --------------------------------------------------------------------- 子命令
def cmd_scan(args: argparse.Namespace) -> int:
    print(f"正在扫描 BLE 设备 {args.timeout:.1f} 秒 ...")
    try:
        devices = asyncio.run(scan_devices(timeout=args.timeout))
    except KeyboardInterrupt:
        print("\n扫描已取消。")
        return 130
    except Exception as exc:
        print(f"扫描失败：{exc}")
        print("请确认电脑蓝牙已打开、系统允许蓝牙访问后重试。")
        return 1
    if not devices:
        print("未扫描到任何 BLE 设备。请确认 IMU 已开机（按按键唤醒）并处于广播状态。")
        return 0
    print("扫描结果（WT 开头设备已优先标注，但本工具不会仅凭名称自动连接）：")
    print("  序号  名称                         地址/标识                                      信号")
    for idx, dev in enumerate(devices, 1):
        tag = " [WT]" if dev.is_wt_prefixed else ""
        rssi = f"{dev.rssi} dBm" if dev.rssi is not None else "未知"
        print(f"  {idx:2d}.   {dev.name}{tag:<6}  {dev.address:<44}  {rssi}")
    print("下一步: python imu_test.py inspect --device <地址/标识>")
    return 0


def cmd_inspect(args: argparse.Namespace) -> int:
    async def _run() -> int:
        conn = IMUConnection(args.device, timeout=args.timeout)
        print(f"正在连接设备 {args.device} ...")
        try:
            await conn.connect()
        except Exception as exc:
            print(f"连接失败：{exc}")
            return 1
        try:
            print(f"已连接：{conn.name or '(未知名称)'}  地址/标识: {conn.address}")
            _print_services(conn)
            print("提示: 请将实际枚举到的 notify/write UUID 记录到 Development_Log，")
            print("      后续 record 时如存在多个候选，用 --notify-uuid / --write-uuid 指定。")
        finally:
            await conn.disconnect()
            print("已断开连接。")
        return 0

    try:
        return asyncio.run(_run())
    except KeyboardInterrupt:
        print("\n操作已取消。")
        return 130
    except Exception as exc:
        print(f"查看 GATT 失败：{exc}")
        return 1


def _select_device_interactively(args: argparse.Namespace) -> str | None:
    print(f"未指定 --device，正在扫描 BLE 设备 {args.scan_timeout:.1f} 秒 ...")
    try:
        devices = asyncio.run(scan_devices(timeout=args.scan_timeout))
    except KeyboardInterrupt:
        print("\n扫描已取消。")
        return None
    except Exception as exc:
        print(f"扫描失败：{exc}")
        return None
    if not devices:
        print("未扫描到任何 BLE 设备。请确认 IMU 已开机（按按键唤醒）并重试。")
        return None
    print("扫描到的 BLE 设备（WT 开头优先显示）：")
    for idx, dev in enumerate(devices, 1):
        tag = " [WT]" if dev.is_wt_prefixed else ""
        rssi = f"{dev.rssi} dBm" if dev.rssi is not None else "未知"
        print(f"  {idx:2d}. {dev.name}{tag}  地址/标识: {dev.address}  信号: {rssi}")
    if not sys.stdin.isatty():
        print("当前不是交互式终端，请使用 --device <地址/标识> 指定设备。")
        return None
    raw = input("请输入要连接的设备序号：").strip()
    if not raw.isdigit() or not (1 <= int(raw) <= len(devices)):
        print("序号无效，已取消。")
        return None
    chosen = devices[int(raw) - 1]
    print(f"已选择：{chosen.name}  地址/标识: {chosen.address}")
    return chosen.address


async def _record_once(
    args: argparse.Namespace, address: str
) -> tuple[int, str, Path | None]:
    loop = asyncio.get_running_loop()
    stop_event = asyncio.Event()
    state: dict[str, Any] = {
        "reason": None,
        "fatal_error": None,
        "connected": False,
        "expected_disconnect": False,
        "session": None,
        "disconnect_info": None,
    }

    def request_stop(reason: str) -> None:
        if state["reason"] is None:
            state["reason"] = reason
        try:
            loop.call_soon_threadsafe(stop_event.set)
        except RuntimeError:
            stop_event.set()

    def on_disconnect(_client: Any) -> None:
        state["connected"] = False
        if state["expected_disconnect"]:
            return
        mono = time.monotonic_ns()
        utc = utc_now_iso()
        note = "BLE 连接意外断开（设备端或系统断开）"
        state["disconnect_info"] = {"monotonic_ns": mono, "utc_time": utc, "note": note}
        session = state.get("session")
        if session is not None and not session.ended:
            try:
                session.record_disconnect(note, monotonic_ns=mono, utc_time=utc)
            except Exception:
                pass
        request_stop("disconnected")

    # 安装 Ctrl+C 处理：第一次请求正常停止，第二次强制中断
    old_sigint = None
    try:
        def _sigint(_signum: int, _frame: Any) -> None:
            if state["reason"] is None and not stop_event.is_set():
                request_stop("stopped_by_user")
                print("\n收到 Ctrl+C，正在停止采集并保存已收到数据 ...", flush=True)
            else:
                raise KeyboardInterrupt

        old_sigint = signal.signal(signal.SIGINT, _sigint)
    except (ValueError, OSError):
        old_sigint = None

    conn = IMUConnection(address, disconnected_callback=on_disconnect, timeout=args.timeout)
    session: AcquisitionSession | None = None
    out_dir: Path | None = None
    try:
        print(f"正在连接设备 {address} ...")
        try:
            await conn.connect()
        except Exception as exc:
            print(f"连接失败：{exc}")
            print("请确认设备已开机、在电脑附近，并先用 inspect 命令验证可连接。")
            return 1, "connect_failed", None
        state["connected"] = True
        print(f"已连接：{conn.name or '(未知名称)'}  地址/标识: {conn.address}")
        _print_services(conn)

        # 选择 notify characteristic（必须由实机枚举确定）
        try:
            notify_char = conn.find_notify_characteristic(args.notify_uuid)
        except CharacteristicSelectionError as exc:
            if (
                args.notify_uuid is None
                and len(conn.notify_candidates) > 1
                and sys.stdin.isatty()
            ):
                print(str(exc))
                notify_char = await asyncio.to_thread(
                    _prompt_char_choice, conn.notify_candidates, "notify"
                )
                if notify_char is None:
                    print("未选择有效的 notify characteristic，已中止。")
                    await conn.disconnect()
                    return 1, "char_selection_failed", None
            else:
                print(f"无法确定 notify characteristic：{exc}")
                print(
                    "请运行 python imu_test.py inspect --device <地址/标识> 查看枚举结果，"
                    "再用 --notify-uuid 指定。"
                )
                await conn.disconnect()
                return 1, "char_selection_failed", None
        print(f"使用 notify characteristic: {notify_char.uuid}")

        # 仅当显式 --set-rate 时才选择 write characteristic 并发送指令
        write_char = None
        prior_commands: list[dict[str, Any]] = []
        if args.set_rate is not None:
            # 优先限制在与 notify 相同的服务内，避免误选通用 GATT 服务的可写特征
            same_service_writes = [
                c
                for c in conn.write_candidates
                if str(getattr(c, "service_uuid", "")) == str(notify_char.service_uuid)
            ]
            write_pool = same_service_writes or conn.write_candidates
            try:
                if args.write_uuid is not None:
                    write_char = conn.find_write_characteristic(args.write_uuid, required=True)
                elif len(write_pool) == 1:
                    write_char = write_pool[0]
                elif len(write_pool) == 0:
                    raise CharacteristicSelectionError("该设备没有可写入的 characteristic")
                else:
                    raise CharacteristicSelectionError(
                        "存在多个 write 候选，请用 --write-uuid 指定："
                        + "; ".join(
                            f"{c.uuid} ({','.join(c.properties)})" for c in write_pool
                        )
                    )
            except CharacteristicSelectionError as exc:
                if (
                    args.write_uuid is None
                    and len(write_pool) > 1
                    and sys.stdin.isatty()
                ):
                    print(str(exc))
                    write_char = await asyncio.to_thread(
                        _prompt_char_choice, write_pool, "write"
                    )
                else:
                    write_char = None
                if write_char is None:
                    print(f"无法确定 write characteristic：{exc}")
                    await conn.disconnect()
                    return 1, "char_selection_failed", None
            print(f"使用 write characteristic: {write_char.uuid}")

            command_steps = [
                ("解锁（10 秒内有效）", UNLOCK_COMMAND, 0.2),
                (f"设置回传速率为 {args.set_rate} Hz", build_set_rate_command(args.set_rate), 0.2),
                ("保存配置", SAVE_COMMAND, 0.0),
            ]
            print(f"即将向设备发送配置指令（目标回传速率 {args.set_rate} Hz）：")
            for purpose, command, delay in command_steps:
                mono = time.monotonic_ns()
                utc = utc_now_iso()
                ok = True
                err: str | None = None
                try:
                    await conn.send_command(write_char, command)
                except Exception as exc:  # noqa: BLE001
                    ok = False
                    err = str(exc)
                prior_commands.append(
                    {
                        "purpose": purpose,
                        "hex": _join_hex(command),
                        "success": ok,
                        "error": err,
                        "monotonic_ns": mono,
                        "utc_time": utc,
                    }
                )
                print(f"  {purpose}: {_join_hex(command)} -> {'成功' if ok else '失败: ' + str(err)}")
                if not ok:
                    print("配置指令发送失败，已中止采集（不在配置未确认的情况下继续）。")
                    await conn.disconnect()
                    return 1, "command_failed", None
                if delay > 0:
                    await asyncio.sleep(delay)

        # 创建唯一的输出目录与文件
        try:
            out_dir = _prepare_output_dir(args.out)
            store = CaptureStore(out_dir)
        except Exception as exc:
            print(f"无法创建输出目录或文件：{exc}")
            await conn.disconnect()
            return 1, "storage_failed", None

        device_info = {
            "name": conn.name or "",
            "address": address,
            "notify_uuid": str(notify_char.uuid),
            "write_uuid": str(write_char.uuid) if write_char is not None else None,
            "services": conn.services_info,
        }
        rate_config = "command_sent" if args.set_rate is not None else "unchanged_device_default"
        session = AcquisitionSession(
            store,
            device_info=device_info,
            configured_rate_hz=args.set_rate,
            rate_configuration=rate_config,
            prior_commands=prior_commands,
            notes=[
                "阶段 1 独立调试工具（真实设备采集）。",
                "默认不向传感器发送任何配置指令；仅 --set-rate 时发送解锁/设置速率/保存。",
            ],
        )
        state["session"] = session

        def on_notify(_sender: Any, data: bytearray) -> None:
            try:
                sess = state["session"]
                if sess is not None and not sess.ended:
                    sess.on_notification(bytes(data))
            except Exception as exc:  # noqa: BLE001
                state["fatal_error"] = f"通知处理或文件写入失败：{exc}"
                request_stop("error")

        try:
            await conn.subscribe(notify_char, on_notify)
        except Exception as exc:
            print(f"订阅 notify 失败：{exc}")
            payload = session.finish("error", note=f"订阅 notify 失败：{exc}")
            await conn.disconnect()
            _print_final_summary(payload, out_dir, f"订阅 notify 失败：{exc}")
            return 1, "error", out_dir

        print(
            f"已订阅通知，开始采集。按 Ctrl+C 可手动停止"
            + (
                "；或等待设定时长结束。"
                if args.duration > 0
                else "（--duration 0：持续采集直到按 Ctrl+C）。"
            ),
            flush=True,
        )

        async def _display_loop() -> None:
            while True:
                await asyncio.sleep(max(0.2, args.display_interval))
                if session.ended:
                    return
                print(_format_snapshot(session.snapshot(connected=state["connected"])), flush=True)

        async def _flush_loop() -> None:
            while True:
                await asyncio.sleep(1.0)
                if session.ended:
                    return
                try:
                    session.flush()
                except Exception as exc:  # noqa: BLE001
                    state["fatal_error"] = f"写入文件失败：{exc}"
                    request_stop("error")
                    return

        display_task = asyncio.create_task(_display_loop())
        flush_task = asyncio.create_task(_flush_loop())
        try:
            if args.duration > 0:
                deadline = loop.time() + args.duration
                remaining = deadline - loop.time()
                if remaining > 0 and not stop_event.is_set():
                    try:
                        await asyncio.wait_for(stop_event.wait(), timeout=remaining)
                    except asyncio.TimeoutError:
                        pass
                if state["reason"] is None:
                    state["reason"] = "completed"
            else:
                await stop_event.wait()
        finally:
            for task in (display_task, flush_task):
                task.cancel()
            await asyncio.gather(display_task, flush_task, return_exceptions=True)

        reason = state["reason"] or "stopped_by_user"
        if reason == "disconnected":
            note = (state.get("disconnect_info") or {}).get("note", "BLE 连接意外断开")
        elif reason == "error":
            note = state.get("fatal_error") or "采集过程发生错误"
        elif reason == "completed":
            note = f"达到设定采集时长 {args.duration} 秒"
        else:
            note = "用户按 Ctrl+C 手动停止（正常停止并保留已采数据）"

        try:
            await conn.stop_subscription(notify_char)
        except Exception:
            pass

        state["expected_disconnect"] = True
        payload = session.finish(reason, note=note)
        try:
            await conn.disconnect()
        except Exception:
            pass
        state["connected"] = False

        _print_final_summary(payload, out_dir, note)
        if reason == "completed" or reason == "stopped_by_user":
            return 0, reason, out_dir
        if reason == "disconnected":
            print("警告：采集期间 BLE 连接断开。已采数据保留在文件中，断开后的数据缺失，")
            print("      本次记录不会冒充连续采集；请检查设备电量/距离后重新采集。")
            return 3, reason, out_dir
        print(f"错误：{note}。已尽量保留已采数据。")
        return 1, reason, out_dir
    except KeyboardInterrupt:
        # 强制中断：尽量收尾保存
        if session is not None and not session.ended:
            try:
                session.finish("error", note="用户强制中断（第二次 Ctrl+C）")
            except Exception:
                pass
        try:
            state["expected_disconnect"] = True
            await conn.disconnect()
        except Exception:
            pass
        print("\n已强制中断，已尝试保留已写入的数据。")
        return 130, "interrupted", out_dir
    finally:
        if old_sigint is not None:
            try:
                signal.signal(signal.SIGINT, old_sigint)
            except (ValueError, OSError):
                pass


def cmd_record(args: argparse.Namespace) -> int:
    if args.duration < 0:
        print("--duration 不能为负数；0 表示一直采集直到按 Ctrl+C。")
        return 2
    if args.display_interval <= 0:
        print("--display-interval 必须大于 0。")
        return 2

    address = args.device
    if not address:
        address = _select_device_interactively(args)
        if not address:
            return 1

    while True:
        try:
            code, status, _out_dir = asyncio.run(_record_once(args, address))
        except KeyboardInterrupt:
            print("\n已强制中断。")
            return 130
        except Exception as exc:
            print(f"采集过程发生未预期错误：{exc}")
            return 1

        if args.no_reconnect_prompt or args.out is not None or not sys.stdin.isatty():
            return code
        try:
            answer = input(
                "输入 r 后回车：重新连接并开始新一次采集；直接回车：退出。 "
            ).strip().lower()
        except EOFError:
            return code
        if answer != "r":
            return code


# --------------------------------------------------------------------- 入口
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="imu_test.py",
        description="BalanceCollector 阶段 1：WT9011DCL-BT50 BLE IMU 独立调试工具",
    )
    parser.add_argument("--version", action="version", version=f"balance-collector {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_scan = sub.add_parser("scan", help="扫描附近 BLE 设备并列出名称/地址/信号")
    p_scan.add_argument("--timeout", type=float, default=5.0, help="扫描时长（秒），默认 5")
    p_scan.set_defaults(func=cmd_scan)

    p_inspect = sub.add_parser("inspect", help="连接设备并枚举 GATT 服务与 characteristic")
    p_inspect.add_argument("--device", required=True, help="设备地址/标识（来自 scan 结果）")
    p_inspect.add_argument("--timeout", type=float, default=20.0, help="连接超时（秒），默认 20")
    p_inspect.set_defaults(func=cmd_inspect)

    p_record = sub.add_parser("record", help="连接并采集 IMU 原始数据，保存 CSV 与质量日志")
    p_record.add_argument("--device", default=None, help="设备地址/标识；不填则先扫描并交互选择")
    p_record.add_argument("--scan-timeout", type=float, default=5.0, help="未指定设备时的扫描时长（秒）")
    p_record.add_argument(
        "--duration",
        type=float,
        default=25.0,
        help="采集时长（秒），默认 25；0 表示一直采集直到按 Ctrl+C",
    )
    p_record.add_argument("--out", default=None, help="输出目录；默认 data/imu_test/<UTC时间>，不允许覆盖已有目录")
    p_record.add_argument(
        "--set-rate",
        type=int,
        choices=(10, 50, 100),
        default=None,
        help="可选：发送解锁/设置回传速率/保存指令（默认不发送任何配置指令）",
    )
    p_record.add_argument("--notify-uuid", default=None, help="手动指定 notify characteristic UUID（多个候选时）")
    p_record.add_argument("--write-uuid", default=None, help="手动指定 write characteristic UUID（--set-rate 时）")
    p_record.add_argument("--display-interval", type=float, default=2.0, help="实时显示刷新间隔（秒），默认 2")
    p_record.add_argument("--timeout", type=float, default=20.0, help="连接超时（秒），默认 20")
    p_record.add_argument("--no-reconnect-prompt", action="store_true", help="结束时不询问是否重新连接")
    p_record.set_defaults(func=cmd_record)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        print("\n操作已取消。")
        return 130
