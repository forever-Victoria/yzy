"""阶段 3 GUI 用 BLE 后台线程：在独立 asyncio 线程中扫描/连接/订阅，不阻塞界面。"""

from __future__ import annotations

import asyncio
import threading
from dataclasses import asdict
from typing import Any

from PySide6.QtCore import QObject, Signal

from .commands import SAVE_COMMAND, UNLOCK_COMMAND, build_set_rate_command
from .imu_client import (
    CharacteristicSelectionError,
    IMUConnection,
    scan_devices,
)


class BleWorker(QObject):
    """BLE 异步操作线程的 Qt 信号桥。所有信号可跨线程安全连接到界面槽函数。"""

    devices_ready = Signal(list)
    scan_failed = Signal(str)
    connected = Signal(dict)
    connect_failed = Signal(str)
    disconnected = Signal(str, bool)  # note, unexpected
    notification = Signal(bytes)

    def __init__(self) -> None:
        super().__init__()
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._run_loop, name="BalanceCollector-BLE", daemon=True
        )
        self._thread.start()
        self._conn: IMUConnection | None = None
        self._notify_char: Any = None
        self._write_char: Any = None
        self._connected = False
        self._manual_disconnect = False
        self._scanning = False
        self._connecting = False
        self._closing = False

    # ------------------------------------------------------------------ 线程
    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def _submit(self, coro: Any) -> None:
        if self._closing or self._loop.is_closed():
            coro.close()
            return
        asyncio.run_coroutine_threadsafe(coro, self._loop)

    @property
    def is_connected(self) -> bool:
        return self._connected

    # ------------------------------------------------------------------ 对外接口
    def scan_async(self, timeout: float = 5.0) -> None:
        self._submit(self._scan(timeout))

    def connect_async(
        self,
        address: str,
        *,
        set_rate: int | None = None,
        notify_uuid: str | None = None,
        write_uuid: str | None = None,
        timeout: float = 20.0,
        scan_timeout: float = 15.0,
    ) -> None:
        self._submit(
            self._connect(
                address,
                set_rate=set_rate,
                notify_uuid=notify_uuid,
                write_uuid=write_uuid,
                timeout=timeout,
                scan_timeout=scan_timeout,
            )
        )

    def disconnect_async(self) -> None:
        self._submit(self._disconnect())

    def shutdown(self) -> None:
        if getattr(self, "_shutdown_done", False):
            return
        self._shutdown_done = True
        self._closing = True
        try:
            if self._loop.is_running():
                coro = self._cleanup_connection()
                try:
                    future = asyncio.run_coroutine_threadsafe(coro, self._loop)
                    future.result(timeout=3.0)
                except Exception:
                    coro.close()
        except Exception:
            pass
        try:
            if self._loop.is_running():
                self._loop.call_soon_threadsafe(self._loop.stop)
        except Exception:
            pass
        self._thread.join(timeout=2.0)
        try:
            if not self._loop.is_closed():
                self._loop.close()
        except Exception:
            pass

    # ------------------------------------------------------------------ 协程
    async def _scan(self, timeout: float) -> None:
        if self._scanning:
            return
        self._scanning = True
        try:
            devices = await scan_devices(timeout=timeout)
            self.devices_ready.emit([asdict(d) for d in devices])
        except Exception as exc:  # noqa: BLE001
            self.scan_failed.emit(f"BLE 扫描失败：{exc}")
        finally:
            self._scanning = False

    async def _cleanup_connection(self) -> None:
        conn = self._conn
        notify_char = self._notify_char
        self._conn = None
        self._notify_char = None
        self._write_char = None
        self._connected = False
        if conn is not None:
            try:
                if notify_char is not None:
                    await conn.stop_subscription(notify_char)
            except Exception:
                pass
            try:
                await conn.disconnect()
            except Exception:
                pass

    async def _connect(
        self,
        address: str,
        *,
        set_rate: int | None,
        notify_uuid: str | None,
        write_uuid: str | None,
        timeout: float,
        scan_timeout: float,
    ) -> None:
        if self._connecting:
            return
        self._connecting = True
        self._manual_disconnect = False
        try:
            if self._conn is not None:
                self._manual_disconnect = True
                await self._cleanup_connection()
                self._manual_disconnect = False

            def _on_disconnected(_client: Any) -> None:
                if self._manual_disconnect:
                    return
                if not self._connected:
                    return
                self._connected = False
                self._conn = None
                self._notify_char = None
                self._write_char = None
                self.disconnected.emit(
                    "BLE 连接意外断开（设备端或系统断开）", True
                )

            conn = IMUConnection(
                address,
                disconnected_callback=_on_disconnected,
                timeout=timeout,
                scan_timeout=scan_timeout,
            )
            try:
                await conn.connect()
                notify_char = conn.find_notify_characteristic(notify_uuid or None)
                write_char = None
                command_log: list[dict[str, Any]] = []

                if set_rate is not None:
                    # 优先与 notify 同服务的可写特征，避免误选通用 GAP 服务
                    if write_uuid:
                        write_char = conn.find_write_characteristic(
                            write_uuid, required=True
                        )
                    else:
                        same_service = [
                            c
                            for c in conn.write_candidates
                            if str(getattr(c, "service_uuid", ""))
                            == str(notify_char.service_uuid)
                        ]
                        pool = same_service or conn.write_candidates
                        if len(pool) == 1:
                            write_char = pool[0]
                        elif not pool:
                            raise CharacteristicSelectionError(
                                "该设备没有可写入的 characteristic"
                            )
                        else:
                            candidates = "; ".join(
                                f"{c.uuid} ({','.join(c.properties)})" for c in pool
                            )
                            raise CharacteristicSelectionError(
                                f"存在多个 write 候选，请在高级选项填写 write UUID：{candidates}"
                            )

                    steps = [
                        ("解锁（10 秒内有效）", UNLOCK_COMMAND, 0.2),
                        (f"设置回传速率为 {set_rate} Hz", build_set_rate_command(set_rate), 0.2),
                        ("保存配置", SAVE_COMMAND, 0.0),
                    ]
                    for purpose, command, delay in steps:
                        ok = True
                        err: str | None = None
                        try:
                            await conn.send_command(write_char, command)
                        except Exception as exc:  # noqa: BLE001
                            ok = False
                            err = str(exc)
                        command_log.append(
                            {
                                "purpose": purpose,
                                "hex": " ".join(f"{b:02X}" for b in command),
                                "success": ok,
                                "error": err,
                            }
                        )
                        if not ok:
                            raise RuntimeError(
                                f"配置指令发送失败（{purpose}）：{err}"
                            )
                        if delay > 0:
                            await asyncio.sleep(delay)

                def _on_notify(_sender: Any, data: bytearray) -> None:
                    self.notification.emit(bytes(data))

                await conn.subscribe(notify_char, _on_notify)
                self._conn = conn
                self._notify_char = notify_char
                self._write_char = write_char
                self._connected = True
                self._manual_disconnect = False
                info = {
                    "name": conn.name or "",
                    "address": address,
                    "notify_uuid": str(notify_char.uuid),
                    "write_uuid": str(write_char.uuid) if write_char is not None else None,
                    "configured_rate_hz": set_rate,
                    "rate_configuration": (
                        "command_sent" if set_rate is not None else "unchanged_device_default"
                    ),
                    "commands": command_log,
                    "services": conn.services_info,
                }
                self.connected.emit(info)
            except Exception as exc:  # noqa: BLE001
                self._manual_disconnect = True
                await self._cleanup_connection()
                self.connect_failed.emit(f"连接/初始化失败：{exc}")
        finally:
            self._connecting = False

    async def _disconnect(self) -> None:
        self._manual_disconnect = True
        await self._cleanup_connection()
        self.disconnected.emit("记录者手动断开 IMU", False)
