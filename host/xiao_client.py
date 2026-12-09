#!/usr/bin/env python3
"""Host-side JSON-line serial controller and CLI for Seeed Studio XIAO ESP32S3 Plus MVP-2."""

from __future__ import annotations

import argparse
import json
import sys
import time
from typing import Any

import serial
import serial.tools.list_ports

SUPPORTED_VIDS = {0x303A, 0x2886}


def find_xiao_port(preferred: str | None = None) -> str:
    """Detect Espressif/Seeed USB port (VID 0x303A / 0x2886) or fall back to preferred/COM7."""
    ports = list(serial.tools.list_ports.comports())
    if preferred:
        for p in ports:
            if p.device.upper() == preferred.upper():
                return p.device
    for p in ports:
        if p.vid in SUPPORTED_VIDS:
            return p.device
    return preferred or "COM7"


def wait_for_xiao_port(timeout: float = 12.0, preferred: str | None = None) -> str:
    """Wait until an Espressif/Seeed serial port appears."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for p in serial.tools.list_ports.comports():
            if p.vid in SUPPORTED_VIDS:
                return p.device
            if preferred and p.device.upper() == preferred.upper():
                return p.device
        time.sleep(0.25)
    raise TimeoutError("Timed out waiting for XIAO ESP32S3 Plus serial port")


class XiaoClient:
    """Synchronous JSON-line client over USB CDC serial."""

    def __init__(self, port: str | None = None, baud: int = 115200, timeout: float = 15.0) -> None:
        self.port = find_xiao_port(port)
        self.baud = baud
        self.timeout = timeout
        self._ser = serial.Serial()
        self._ser.port = self.port
        self._ser.baudrate = self.baud
        self._ser.timeout = 0.2
        self._ser.write_timeout = 2.0
        self._ser.dtr = False
        self._ser.rts = False

    def __enter__(self) -> XiaoClient:
        self.open()
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def open(self) -> None:
        if not self._ser.is_open:
            self._ser.dtr = False
            self._ser.rts = False
            self._ser.open()
            self._ser.dtr = True
            self._ser.rts = False
            time.sleep(0.2)
            self._ser.reset_input_buffer()

    def close(self) -> None:
        if self._ser.is_open:
            self._ser.close()

    def request(self, cmd: str, timeout: float | None = None, **params: Any) -> dict[str, Any]:
        payload = {"cmd": cmd, **params}
        line = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
        self._ser.reset_input_buffer()
        self._ser.write(line)
        self._ser.flush()

        deadline = time.monotonic() + (timeout or self.timeout)
        buf = bytearray()
        while time.monotonic() < deadline:
            chunk = self._ser.read(self._ser.in_waiting or 1)
            if not chunk:
                continue
            buf.extend(chunk)
            while b"\n" in buf:
                raw_line, _, rest = buf.partition(b"\n")
                buf = bytearray(rest)
                text = raw_line.decode("utf-8", errors="replace").strip()
                if not text.startswith("{"):
                    continue
                try:
                    data = json.loads(text)
                except json.JSONDecodeError:
                    continue
                if isinstance(data, dict):
                    return data
        raise TimeoutError(f"Timed out waiting for JSON response to cmd={cmd!r} on {self.port}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Control XIAO ESP32S3 Plus MVP-2 over serial")
    parser.add_argument("--port", default=None, help="Serial port (default: auto-detect VID 0x303A/0x2886)")
    sub = parser.add_subparsers(dest="action", required=True)

    sub.add_parser("ping")
    sub.add_parser("info")
    sub.add_parser("config")

    p_psram = sub.add_parser("psram")
    p_psram.add_argument("--kb", type=int, default=1024)

    p_led = sub.add_parser("led")
    p_led.add_argument("state", choices=["on", "off", "blink"])
    p_led.add_argument("--count", type=int, default=3)

    p_wifi = sub.add_parser("wifi")
    p_wifi.add_argument("--max", type=int, default=15)

    p_wconn = sub.add_parser("wifi-connect")
    p_wconn.add_argument("ssid")
    p_wconn.add_argument("--password", default="")

    sub.add_parser("wifi-status")
    sub.add_parser("wifi-forget")

    sub.add_parser("ble")
    sub.add_parser("clear-bonds")

    p_mode = sub.add_parser("mode")
    p_mode.add_argument("mode", choices=["ble", "usb"])

    p_slot = sub.add_parser("slot")
    p_slot.add_argument("slot", type=int, choices=range(1, 16), metavar="1..15")
    p_slot.add_argument("--name", default=None)

    p_rslot = sub.add_parser("rename-slot")
    p_rslot.add_argument("slot", type=int, choices=range(1, 16), metavar="1..15")
    p_rslot.add_argument("name")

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
    p_swipe.add_argument("--profile", choices=["linear", "ease_out", "fling"], default=None)
    p_swipe.add_argument("--brake-ms", type=int, default=None)
    p_swipe.add_argument("--hold-end-ms", type=int, default=None)

    p_scroll = sub.add_parser("scroll")
    p_scroll.add_argument("--mode", choices=["precise", "fast"], default="precise")
    p_scroll.add_argument("--dy", type=float, default=0.30)
    p_scroll.add_argument("--direction", choices=["down", "up", "left", "right"], default="down")
    p_scroll.add_argument("--intensity", choices=["light", "medium", "hard"], default="medium")
    p_scroll.add_argument("--count", type=int, default=1)
    p_scroll.add_argument("--x", type=float, default=0.5)
    p_scroll.add_argument("--slop", type=float, default=None)
    p_scroll.add_argument("--brake-ms", type=int, default=140)
    p_scroll.add_argument("--hold-end-ms", type=int, default=60)
    p_scroll.add_argument("--settle-sec", type=float, default=0.65)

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

    p_batch = sub.add_parser("batch")
    p_batch.add_argument("steps_json", help="JSON array of step objects")

    args = parser.parse_args(argv)
    with XiaoClient(port=args.port) as client:
        if args.action == "ping":
            res = client.request("ping")
        elif args.action in ("info", "config"):
            res = client.request("config_get")
        elif args.action == "psram":
            res = client.request("psram_test", kb=args.kb, timeout=20.0)
        elif args.action == "led":
            res = client.request("led", state=args.state, count=args.count)
        elif args.action == "wifi":
            res = client.request("wifi_scan", max_results=args.max, timeout=20.0)
        elif args.action == "wifi-connect":
            res = client.request("wifi_connect", ssid=args.ssid, password=args.password, timeout=20.0)
        elif args.action == "wifi-status":
            res = client.request("wifi_status")
        elif args.action == "wifi-forget":
            res = client.request("wifi_forget")
        elif args.action == "ble":
            res = client.request("ble_status")
        elif args.action == "clear-bonds":
            res = client.request("ble_clear_bonds")
        elif args.action == "mode":
            res = client.request("set_mode", mode=args.mode)
        elif args.action == "slot":
            kw: dict[str, Any] = {"slot": args.slot}
            if args.name is not None:
                kw["name"] = args.name
            res = client.request("set_slot", **kw)
        elif args.action == "rename-slot":
            res = client.request("rename_slot", slot=args.slot, name=args.name)
        elif args.action == "move":
            res = client.request("mouse_move", dx=args.dx, dy=args.dy, wheel=args.wheel)
        elif args.action == "goto":
            res = client.request("mouse_goto", x=args.x, y=args.y)
        elif args.action == "click-at":
            res = client.request("tap", x=args.x, y=args.y, button=args.button, count=args.count)
        elif args.action == "long-press":
            res = client.request("long_press", x=args.x, y=args.y, ms=args.ms, button=args.button, timeout=20.0)
        elif args.action == "swipe":
            swipe_kw: dict[str, Any] = {
                "x1": args.x1,
                "y1": args.y1,
                "x2": args.x2,
                "y2": args.y2,
                "duration_ms": args.duration,
                "button": args.button,
                "timeout": 20.0,
            }
            if args.profile is not None:
                swipe_kw["profile"] = args.profile
            if args.brake_ms is not None:
                swipe_kw["brake_ms"] = args.brake_ms
            if args.hold_end_ms is not None:
                swipe_kw["hold_end_ms"] = args.hold_end_ms
            res = client.request("swipe", **swipe_kw)
        elif args.action == "scroll":
            try:
                from host.scroll_controller import ScrollController
            except ImportError:
                from scroll_controller import ScrollController
            sc = ScrollController(client)
            if args.mode == "fast":
                res = sc.fast_scroll(
                    direction=args.direction,
                    intensity=args.intensity,
                    count=args.count,
                    x=args.x,
                    settle_sec=args.settle_sec,
                )
            else:
                res = sc.precise_scroll(
                    dy=args.dy,
                    x=args.x,
                    slop=args.slop,
                    brake_ms=args.brake_ms,
                    hold_end_ms=args.hold_end_ms,
                )
        elif args.action == "click":
            res = client.request("mouse_click", button=args.button, count=args.count)
        elif args.action == "drag":
            res = client.request("mouse_drag", dx=args.dx, dy=args.dy, steps=args.steps, button=args.button)
        elif args.action == "text":
            res = client.request("key_text", text=args.text, timeout=20.0)
        elif args.action == "tap":
            res = client.request("key_tap", key=args.key, mods=args.mods)
        elif args.action == "batch":
            res = client.request("hid_batch", steps=json.loads(args.steps_json), timeout=25.0)
        else:
            raise AssertionError(f"Unhandled action: {args.action}")

    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
