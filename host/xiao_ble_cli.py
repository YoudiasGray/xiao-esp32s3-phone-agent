#!/usr/bin/env python3
"""PC-side BLE GATT & HTTP LAN controller CLI for Seeed Studio XIAO ESP32S3 Plus."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from typing import Any

import requests
from bleak import BleakClient, BleakScanner

CFG_SVC_UUID = "6e400001-b5a3-f393-e0a9-e50e24dcca9e"
CFG_RX_UUID = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"
CFG_TX_UUID = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"


async def scan_xiao_devices(timeout: float = 5.0, name_prefix: str = "XIAO-HID") -> list[dict[str, Any]]:
    """Scan nearby BLE devices matching XIAO-HID or the custom config service UUID."""
    discovered = await BleakScanner.discover(timeout=timeout, return_adv=True)
    matches: list[dict[str, Any]] = []
    for dev, adv in discovered.values():
        name = dev.name or adv.local_name or ""
        uuids = [u.lower() for u in (adv.service_uuids or [])]
        if name_prefix.lower() in name.lower() or CFG_SVC_UUID in uuids:
            matches.append({
                "name": name or "XIAO-BLE",
                "address": dev.address,
                "rssi": adv.rssi,
            })
    matches.sort(key=lambda item: item["rssi"], reverse=True)
    return matches


class XiaoBleClient:
    """Async BLE GATT JSON-line client for XIAO ESP32S3 Plus."""

    def __init__(self, target: str | None = None, connect_timeout: float = 12.0) -> None:
        self.target = target
        self.connect_timeout = connect_timeout
        self._client: BleakClient | None = None
        self._rx_buf = bytearray()
        self._queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.device_name: str = ""
        self.device_address: str = ""

    @property
    def is_connected(self) -> bool:
        return self._client is not None and self._client.is_connected

    async def __aenter__(self) -> XiaoBleClient:
        await self.connect()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.disconnect()

    async def connect(self) -> None:
        target = self.target
        def _match(dev, adv) -> bool:
            name = dev.name or adv.local_name or ""
            if target:
                return (
                    dev.address.lower() == target.lower()
                    or target.lower() in name.lower()
                )
            uuids = [u.lower() for u in (adv.service_uuids or [])]
            return "xiao-hid" in name.lower() or CFG_SVC_UUID in uuids

        dev = await BleakScanner.find_device_by_filter(_match, timeout=8.0)
        if dev is None:
            raise RuntimeError(
                f"未扫描到匹配的 XIAO BLE 设备 (target={target or 'XIAO-HID*'})"
            )
        self.device_name = dev.name or "XIAO-HID"
        self.device_address = dev.address
        self._rx_buf.clear()
        while not self._queue.empty():
            self._queue.get_nowait()

        self._client = BleakClient(dev, timeout=self.connect_timeout)
        await self._client.connect()
        await self._client.start_notify(CFG_TX_UUID, self._on_notify)

    async def disconnect(self) -> None:
        if self._client is not None:
            try:
                if self._client.is_connected:
                    await self._client.stop_notify(CFG_TX_UUID)
            except Exception:
                pass
            try:
                await self._client.disconnect()
            except Exception:
                pass
            self._client = None

    def _on_notify(self, _sender: Any, data: bytearray) -> None:
        self._rx_buf.extend(data)
        while b"\n" in self._rx_buf:
            raw, _, rest = self._rx_buf.partition(b"\n")
            self._rx_buf = bytearray(rest)
            text = raw.decode("utf-8", errors="replace").strip()
            if not text.startswith("{"):
                continue
            try:
                obj = json.loads(text)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                self._queue.put_nowait(obj)

    async def request(self, cmd: str, timeout: float = 18.0, **params: Any) -> dict[str, Any]:
        if not self.is_connected or self._client is None:
            raise RuntimeError("BLE 未连接")
        while not self._queue.empty():
            self._queue.get_nowait()
        payload = (json.dumps({"cmd": cmd, **params}, separators=(",", ":")) + "\n").encode("utf-8")
        mtu = getattr(self._client, "mtu_size", 23) or 23
        chunk_size = max(20, min(mtu - 3, 180))
        for off in range(0, len(payload), chunk_size):
            await self._client.write_gatt_char(
                CFG_RX_UUID, payload[off : off + chunk_size], response=False
            )
        return await asyncio.wait_for(self._queue.get(), timeout=timeout)


class XiaoHttpClient:
    """Synchronous HTTP LAN client for XIAO ESP32S3 Plus."""

    def __init__(self, host: str, token: str = "") -> None:
        clean = host.strip().rstrip("/")
        if not clean.startswith(("http://", "https://")):
            clean = f"http://{clean}"
        self.base_url = clean
        self.token = token.strip()

    def request(self, cmd: str, timeout: float = 18.0, **params: Any) -> dict[str, Any]:
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["X-API-Token"] = self.token
        resp = requests.post(
            f"{self.base_url}/api/cmd",
            json={"cmd": cmd, **params},
            headers=headers,
            timeout=timeout,
        )
        resp.raise_for_status()
        return resp.json()


def build_command(args: argparse.Namespace) -> tuple[str, dict[str, Any]]:
    """Translate CLI subcommand arguments into (cmd, params)."""
    act = args.action
    if act == "status":
        return "config_get", {}
    if act == "wifi-scan":
        return "wifi_scan", {"max_results": args.max}
    if act == "wifi-connect":
        return "wifi_connect", {"ssid": args.ssid, "password": args.password, "wait_ms": 9000}
    if act == "wifi-status":
        return "wifi_status", {}
    if act == "wifi-forget":
        return "wifi_forget", {}
    if act == "mode":
        return "set_mode", {"mode": args.mode}
    if act == "slot":
        kw: dict[str, Any] = {"slot": args.slot}
        if args.name is not None:
            kw["name"] = args.name
        return "set_slot", kw
    if act == "rename-slot":
        return "rename_slot", {"slot": args.slot, "name": args.name}
    if act == "clear-bonds":
        return "ble_clear_bonds", {}
    if act == "led":
        return "led", {"state": args.state, "count": args.count}
    if act == "move":
        return "mouse_move", {"dx": args.dx, "dy": args.dy, "wheel": args.wheel}
    if act == "goto":
        return "mouse_goto", {"x": args.x, "y": args.y}
    if act == "click-at":
        return "tap", {"x": args.x, "y": args.y, "button": args.button, "count": args.count}
    if act == "long-press":
        return "long_press", {"x": args.x, "y": args.y, "ms": args.ms, "button": args.button}
    if act == "swipe":
        return "swipe", {
            "x1": args.x1,
            "y1": args.y1,
            "x2": args.x2,
            "y2": args.y2,
            "duration_ms": args.duration,
            "button": args.button,
        }
    if act == "click":
        return "mouse_click", {"button": args.button, "count": args.count}
    if act == "drag":
        return "mouse_drag", {"dx": args.dx, "dy": args.dy, "steps": args.steps, "button": args.button}
    if act == "text":
        return "key_text", {"text": args.text}
    if act == "tap":
        return "key_tap", {"key": args.key, "mods": args.mods}
    raise AssertionError(f"Unsupported action: {act}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PC BLE/HTTP CLI for XIAO ESP32S3 Plus")
    parser.add_argument("--ble", default=None, help="BLE device name or MAC (default: auto-discover XIAO-HID*)")
    parser.add_argument("--http", default=None, help="Use LAN HTTP host/IP instead of BLE (e.g. 192.168.1.50)")
    parser.add_argument("--token", default="", help="Optional API token for HTTP mode")
    sub = parser.add_subparsers(dest="action", required=True)

    p_scan = sub.add_parser("scan", help="Scan nearby XIAO-HID BLE devices")
    p_scan.add_argument("--timeout", type=float, default=5.0)

    sub.add_parser("status")
    p_wscan = sub.add_parser("wifi-scan")
    p_wscan.add_argument("--max", type=int, default=15)

    p_wconn = sub.add_parser("wifi-connect")
    p_wconn.add_argument("ssid")
    p_wconn.add_argument("--password", default="")

    sub.add_parser("wifi-status")
    sub.add_parser("wifi-forget")

    p_mode = sub.add_parser("mode")
    p_mode.add_argument("mode", choices=["ble", "usb"])

    p_slot = sub.add_parser("slot")
    p_slot.add_argument("slot", type=int, choices=range(1, 16), metavar="1..15")
    p_slot.add_argument("--name", default=None)

    p_rslot = sub.add_parser("rename-slot")
    p_rslot.add_argument("slot", type=int, choices=range(1, 16), metavar="1..15")
    p_rslot.add_argument("name")

    sub.add_parser("clear-bonds")

    p_led = sub.add_parser("led")
    p_led.add_argument("state", choices=["on", "off", "blink"])
    p_led.add_argument("--count", type=int, default=3)

    p_move = sub.add_parser("move")
    p_move.add_argument("dx", type=int)
    p_move.add_argument("dy", type=int)
    p_move.add_argument("--wheel", type=int, default=0)

    p_goto = sub.add_parser("goto")
    p_goto.add_argument("x", type=float)
    p_goto.add_argument("y", type=float)

    p_click_at = sub.add_parser("click-at")
    p_click_at.add_argument("x", type=float)
    p_click_at.add_argument("y", type=float)
    p_click_at.add_argument("--button", choices=["left", "right", "middle"], default="left")
    p_click_at.add_argument("--count", type=int, default=1)

    p_lpress = sub.add_parser("long-press")
    p_lpress.add_argument("x", type=float)
    p_lpress.add_argument("y", type=float)
    p_lpress.add_argument("--ms", type=int, default=700)
    p_lpress.add_argument("--button", choices=["left", "right", "middle"], default="left")

    p_swipe = sub.add_parser("swipe")
    p_swipe.add_argument("x1", type=float)
    p_swipe.add_argument("y1", type=float)
    p_swipe.add_argument("x2", type=float)
    p_swipe.add_argument("y2", type=float)
    p_swipe.add_argument("--duration", type=int, default=350)
    p_swipe.add_argument("--button", choices=["left", "right", "middle"], default="left")

    p_click = sub.add_parser("click")
    p_click.add_argument("--button", choices=["left", "right", "middle"], default="left")
    p_click.add_argument("--count", type=int, default=1)

    p_drag = sub.add_parser("drag")
    p_drag.add_argument("dx", type=int)
    p_drag.add_argument("dy", type=int)
    p_drag.add_argument("--steps", type=int, default=12)
    p_drag.add_argument("--button", choices=["left", "right", "middle"], default="left")

    p_text = sub.add_parser("text")
    p_text.add_argument("text")

    p_tap = sub.add_parser("tap")
    p_tap.add_argument("key")
    p_tap.add_argument("--mods", nargs="*", default=[])

    args = parser.parse_args(argv)
    if args.action == "scan":
        devices = asyncio.run(scan_xiao_devices(timeout=args.timeout))
        print(json.dumps({"ok": True, "devices": devices}, indent=2, ensure_ascii=False))
        return 0

    cmd, params = build_command(args)
    if args.http:
        res = XiaoHttpClient(args.http, args.token).request(cmd, **params)
    else:
        async def _run_ble() -> dict[str, Any]:
            async with XiaoBleClient(target=args.ble) as client:
                return await client.request(cmd, **params)
        res = asyncio.run(_run_ble())

    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
