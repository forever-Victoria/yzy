"""Bleak BLE 封装：设备扫描、GATT 枚举、连接与通知订阅。

原则：
  - 资料未给出 GATT 服务/特征 UUID，因此必须通过实际设备枚举确认；
    本模块不硬编码或猜测 UUID。
  - 不根据设备名称自动连接；扫描结果优先标注 WT 开头设备，由用户选择。
  - 仅在用户明确要求并确认可写 characteristic 后才发送配置指令。
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any, Callable

from bleak import BleakClient, BleakScanner
from bleak.backends.characteristic import BleakGATTCharacteristic

WT_NAME_PREFIXES = ("WT",)


class DeviceNotFoundError(RuntimeError):
    """未找到指定 BLE 设备。"""


class CharacteristicSelectionError(RuntimeError):
    """无法唯一确定 notify/write characteristic。"""


@dataclass
class ScannedDevice:
    name: str
    address: str
    rssi: int | None
    is_wt_prefixed: bool


def _is_wt_name(name: str) -> bool:
    upper = name.upper()
    return any(upper.startswith(prefix) for prefix in WT_NAME_PREFIXES)


async def scan_devices(timeout: float = 5.0) -> list[ScannedDevice]:
    """扫描附近 BLE 设备，返回去重后的列表（WT 前缀优先，其次按信号排序）。"""
    discovered = await BleakScanner.discover(timeout=timeout, return_adv=True)
    results: list[ScannedDevice] = []

    if isinstance(discovered, dict):
        items = list(discovered.values())
    else:
        items = list(discovered)

    for item in items:
        adv = None
        if isinstance(item, tuple) and len(item) == 2:
            device, adv = item
        else:
            device = item
        name = getattr(device, "name", None) or getattr(adv, "local_name", None) or "(未知名称)"
        address = getattr(device, "address", "") or ""
        rssi = getattr(adv, "rssi", None) if adv is not None else None
        if rssi is None:
            rssi = getattr(device, "rssi", None)
        results.append(
            ScannedDevice(
                name=str(name),
                address=str(address),
                rssi=int(rssi) if rssi is not None else None,
                is_wt_prefixed=_is_wt_name(str(name)),
            )
        )

    results.sort(
        key=lambda d: (
            not d.is_wt_prefixed,
            -(d.rssi if d.rssi is not None else -999),
            d.name,
            d.address,
        )
    )
    return results


def _normalize_uuid(uuid_text: str) -> str:
    return uuid_text.strip().strip("{}").lower()


def _uuid_matches(char_uuid: str, wanted: str) -> bool:
    """匹配完整 128-bit UUID，或 4/8 位短 UUID（蓝牙基础 UUID 规则）。"""
    c = _normalize_uuid(char_uuid)
    w = _normalize_uuid(wanted)
    if w.startswith("0x"):
        w = w[2:]
    if c == w:
        return True
    if len(w) in (4, 8) and all(ch in "0123456789abcdef" for ch in w):
        padded = w.zfill(8)
        expected = f"{padded[:8]}-0000-1000-8000-00805f9b34fb"
        return c == expected
    return False


def describe_characteristic(char: BleakGATTCharacteristic) -> dict[str, Any]:
    return {
        "uuid": str(char.uuid),
        "description": getattr(char, "description", "") or "",
        "properties": list(char.properties),
        "service_uuid": str(getattr(char, "service_uuid", "") or ""),
    }


async def _resolve_device(address: str, scan_timeout: float) -> Any:
    """在总超时内多次扫描，获取目标设备的 BLEDevice 对象。

    实测 Windows 11 + bleak 3.1 + WT9011DCL-BT50：
      - 直接向 BleakClient 传地址字符串会调用内部 find_device_by_address，
        对部分 BLE 外设不稳定（报 "Device with address ... was not found"）；
      - 单个 BleakScanner.discover() 也可能错过间歇广播的设备。
    因此这里在总超时内分段重复扫描，通过地址匹配拿到 BLEDevice 后再交给
    BleakClient；仍不根据设备名称自动连接。
    """
    target = address.strip().lower()
    total_timeout = max(1.0, float(scan_timeout))
    deadline = time.monotonic() + total_timeout
    attempts = 0
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0.05:
            break
        attempts += 1
        per_attempt = min(4.0, remaining)
        discovered = await BleakScanner.discover(timeout=per_attempt, return_adv=True)
        items = list(discovered.values()) if isinstance(discovered, dict) else list(discovered)
        for item in items:
            if isinstance(item, tuple) and len(item) == 2:
                device = item[0]
            else:
                device = item
            dev_address = (getattr(device, "address", "") or "").strip().lower()
            if dev_address == target:
                return device
        await asyncio.sleep(0.2)
    raise DeviceNotFoundError(
        f"在 {total_timeout:.1f} 秒内（扫描 {attempts} 次）未找到地址/标识为 {address} 的设备；"
        "请确认设备已开机并在附近，可先用 scan 命令确认设备地址/标识仍在广播"
    )


class IMUConnection:
    """一次 BLE 连接的封装，负责枚举 GATT、订阅通知和写入指令。"""

    def __init__(
        self,
        address: str,
        *,
        disconnected_callback: Callable[[Any], None] | None = None,
        timeout: float = 20.0,
        scan_timeout: float = 15.0,
    ) -> None:
        self.address = address
        self._disconnected_callback = disconnected_callback
        self._timeout = timeout
        self._scan_timeout = scan_timeout
        self._device: Any = None
        self._client: BleakClient | None = None
        self.name: str | None = None
        self.services_info: list[dict[str, Any]] = []
        self.notify_candidates: list[BleakGATTCharacteristic] = []
        self.write_candidates: list[BleakGATTCharacteristic] = []

    @property
    def is_connected(self) -> bool:
        return self._client is not None and bool(self._client.is_connected)

    async def connect(self) -> None:
        def _callback(client: BleakClient) -> None:
            if self._disconnected_callback is not None:
                self._disconnected_callback(client)

        if self._device is None:
            self._device = await _resolve_device(self.address, self._scan_timeout)

        client = BleakClient(
            self._device,
            disconnected_callback=_callback,
            timeout=self._timeout,
        )
        await client.connect()
        self._client = client
        try:
            self.name = client.name
        except Exception:
            self.name = None
        await self._enumerate_gatt(client)

    async def _enumerate_gatt(self, client: BleakClient) -> None:
        services_info: list[dict[str, Any]] = []
        notify_candidates: list[BleakGATTCharacteristic] = []
        write_candidates: list[BleakGATTCharacteristic] = []
        for service in client.services:
            s_info: dict[str, Any] = {
                "uuid": str(service.uuid),
                "description": getattr(service, "description", "") or "",
                "characteristics": [],
            }
            for char in service.characteristics:
                props = list(char.properties)
                s_info["characteristics"].append(
                    {
                        "uuid": str(char.uuid),
                        "description": getattr(char, "description", "") or "",
                        "properties": props,
                    }
                )
                if "notify" in props or "indicate" in props:
                    notify_candidates.append(char)
                if "write" in props or "write-without-response" in props:
                    write_candidates.append(char)
            services_info.append(s_info)
        self.services_info = services_info
        self.notify_candidates = notify_candidates
        self.write_candidates = write_candidates

    def find_notify_characteristic(
        self, preferred_uuid: str | None = None
    ) -> BleakGATTCharacteristic:
        if preferred_uuid:
            for char in self.notify_candidates:
                if _uuid_matches(str(char.uuid), preferred_uuid):
                    return char
            available = ", ".join(str(c.uuid) for c in self.notify_candidates) or "无"
            raise CharacteristicSelectionError(
                f"指定的 notify characteristic {preferred_uuid} 不存在；可用候选：{available}"
            )
        if len(self.notify_candidates) == 1:
            return self.notify_candidates[0]
        if not self.notify_candidates:
            raise CharacteristicSelectionError("该设备没有可订阅 notify/indicate 的 characteristic")
        available = "; ".join(
            f"{c.uuid} ({','.join(c.properties)})" for c in self.notify_candidates
        )
        raise CharacteristicSelectionError(
            f"存在多个 notify 候选，请明确指定 notify characteristic UUID：{available}"
        )

    def find_write_characteristic(
        self, preferred_uuid: str | None = None, *, required: bool = True
    ) -> BleakGATTCharacteristic | None:
        if preferred_uuid:
            for char in self.write_candidates:
                if _uuid_matches(str(char.uuid), preferred_uuid):
                    return char
            available = ", ".join(str(c.uuid) for c in self.write_candidates) or "无"
            raise CharacteristicSelectionError(
                f"指定的 write characteristic {preferred_uuid} 不存在；可用候选：{available}"
            )
        if len(self.write_candidates) == 1:
            return self.write_candidates[0]
        if not self.write_candidates:
            if required:
                raise CharacteristicSelectionError("该设备没有可写入的 characteristic")
            return None
        available = "; ".join(
            f"{c.uuid} ({','.join(c.properties)})" for c in self.write_candidates
        )
        raise CharacteristicSelectionError(
            f"存在多个 write 候选，请用 --write-uuid 指定：{available}"
        )

    async def subscribe(
        self,
        char: BleakGATTCharacteristic,
        callback: Callable[[BleakGATTCharacteristic, bytearray], None],
    ) -> None:
        if self._client is None:
            raise RuntimeError("尚未连接设备")
        await self._client.start_notify(char, callback)

    async def stop_subscription(self, char: BleakGATTCharacteristic) -> None:
        if self._client is None:
            return
        await self._client.stop_notify(char)

    async def send_command(
        self,
        char: BleakGATTCharacteristic,
        data: bytes,
        *,
        response: bool | None = None,
    ) -> None:
        if self._client is None:
            raise RuntimeError("尚未连接设备")
        if response is None:
            # 有 write-without-response 时优先无响应写入，否则用有响应写入
            response = "write-without-response" not in char.properties
        await self._client.write_gatt_char(char, data, response=response)

    async def disconnect(self) -> None:
        client = self._client
        if client is None:
            return
        try:
            if client.is_connected:
                await client.disconnect()
        except Exception:
            pass
        finally:
            self._client = None


async def find_device(address: str, timeout: float = 10.0) -> Any:
    return await _resolve_device(address, timeout)


async def quick_connect_test(address: str, timeout: float = 20.0) -> None:
    """连接后立即断开，用于确认地址可连接（主要为调试）。"""
    conn = IMUConnection(address, timeout=timeout)
    await conn.connect()
    try:
        await asyncio.sleep(0.1)
    finally:
        await conn.disconnect()
