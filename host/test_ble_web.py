#!/usr/bin/env python3
"""End-to-end verification for streamlined BLE 3-slot HID + Wi-Fi Web API firmware."""

from __future__ import annotations

import asyncio
import json
import pathlib
import sys
import time

from xiao_ble_cli import XiaoBleClient, scan_xiao_devices
from xiao_client import XiaoClient, wait_for_xiao_port

BASE_DIR = pathlib.Path(__file__).resolve().parent.parent
OUT_PATH = BASE_DIR / "diagnostics" / "raw" / "ble_web_selftest.json"


def wait_ping_serial(preferred: str = "COM7", retries: int = 20) -> tuple[str, dict]:
    last_err: Exception | None = None
    for _ in range(retries):
        try:
            port = wait_for_xiao_port(timeout=4.0, preferred=preferred)
            with XiaoClient(port=port) as client:
                res = client.request("ping", timeout=2.5)
                if res.get("ok"):
                    return port, res
        except Exception as exc:
            last_err = exc
        time.sleep(0.5)
    raise RuntimeError(f"Serial ping failed: {last_err}")


async def verify_ble_air() -> dict:
    devs = await scan_xiao_devices(timeout=6.0)
    assert any(d["name"] == "XIAO-HID-S1" for d in devs), f"XIAO-HID-S1 not in BLE scan: {devs}"
    async with XiaoBleClient(target="XIAO-HID-S1") as ble:
        cfg = await ble.request("config_get")
        wscan = await ble.request("wifi_scan", max_results=10, timeout=20.0)
        goto_res = await ble.request("mouse_goto", x=0.5, y=0.5)
        tap_res = await ble.request("tap", x=0.5, y=0.5)
        swipe_res = await ble.request("swipe", x1=0.5, y1=0.8, x2=0.5, y2=0.2, duration_ms=250)
    assert cfg.get("ok") is True and cfg.get("ble_slot") == 1
    assert cfg.get("hid_pointer_mode") == "absolute"
    assert wscan.get("ok") is True and wscan.get("total_found", 0) > 0
    assert goto_res.get("ok") is True and goto_res.get("raw_x") == 16384 and goto_res.get("raw_y") == 16384
    assert tap_res.get("ok") is True and swipe_res.get("ok") is True
    return {
        "scan": devs,
        "ble_config_get": cfg,
        "ble_wifi_scan_count": wscan["total_found"],
        "ble_abs_hid": {"goto": goto_res, "tap": tap_res, "swipe": swipe_res},
    }


def main() -> int:
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    report: dict = {"timestamp": time.strftime("%Y-%m-%d %H:%M:%S %z"), "checks": {}}

    print("[1/4] Checking COM7 serial ping & config_get...")
    port, ping_res = wait_ping_serial("COM7")
    report["serial_port"] = port
    report["checks"]["serial_ping"] = ping_res
    assert ping_res.get("fw") == "xiao-s3-plus-ble-web"

    need_slot_reset = False
    with XiaoClient(port=port) as client:
        cfg = client.request("config_get")
        need_slot_reset = (cfg.get("ble_slot") != 1)
        if need_slot_reset:
            print(f"Switching NVS ble_slot from {cfg.get('ble_slot')} -> 1...")
            client.request("set_slot", slot=1)
    if need_slot_reset:
        time.sleep(3.5)
        port, _ = wait_ping_serial("COM7")
    if port != report["serial_port"]:
        report["serial_port"] = port

    with XiaoClient(port=port) as client:
        cfg = client.request("config_get")
        report["checks"]["serial_config_get"] = cfg
        assert cfg.get("ok") is True
        expected_ver = (BASE_DIR / "VERSION").read_text(encoding="utf-8").strip()
        assert cfg.get("fw_version") == expected_ver, f"fw_version mismatch: {cfg.get('fw_version')}"
        assert cfg.get("board_variant") == "xiao-esp32s3-plus", f"board_variant: {cfg.get('board_variant')}"
        assert cfg.get("ble_slot") == 1 and cfg.get("ble_name") == "XIAO-HID-S1"
        assert cfg.get("ble_max_slots") == 15
        assert cfg.get("ble_max_bonds") == 16 and cfg.get("ble_max_cccds") == 64
        assert cfg.get("hid_pointer_mode") == "absolute"
        assert "abs_x" in cfg and "abs_y" in cfg
        assert cfg.get("ble_advertising") is True or cfg.get("ble_connected") is True
        assert cfg.get("psram_found") is True and cfg.get("psram_size", 0) >= 8 * 1024 * 1024
        assert cfg.get("flash_size") == 16 * 1024 * 1024
        slots = cfg.get("slots", [])
        assert len({s["ble_addr"] for s in slots}) == 15

        bad_tap = client.request("tap")
        report["checks"]["serial_bad_tap"] = bad_tap
        assert bad_tap.get("ok") is False and bad_tap.get("error") == "missing_xy", f"Unexpected tap validation: {bad_tap}"

        print("[2/4] Serial wifi_scan...")
        wscan = client.request("wifi_scan", max_results=12, timeout=20.0)
        report["checks"]["serial_wifi_scan"] = wscan
        assert wscan.get("ok") is True and wscan.get("total_found", 0) > 0

        already_connected = cfg.get("ble_connected") is True
        if already_connected:
            goto_res = client.request("mouse_goto", x=0.5, y=0.5)
            report["checks"]["serial_mouse_goto"] = goto_res
            assert goto_res.get("ok") is True and goto_res.get("raw_x") == 16384 and goto_res.get("raw_y") == 16384

    if already_connected:
        print("[3/4] BLE already connected to peer; skipping PC bleak scan & verifying serial mouse_goto...")
        report["checks"]["ble_air_skipped_reason"] = "already_connected_to_peer"
        post_ble = {"ble_advertising": False, "ble_connected": True}
        print("[4/4] Skipped post-disconnect advertising check (active peer connection preserved).")
    else:
        print("[3/4] Live PC BLE GATT scan + config_get + wifi_scan + abs HID...")
        ble_res = asyncio.run(verify_ble_air())
        report["checks"]["ble_air"] = ble_res

        print("[4/4] Verifying BLE advertising automatically resumed after disconnect...")
        post_ble = {}
        with XiaoClient(port=port) as client:
            for _ in range(16):
                post_ble = client.request("ble_status")
                if post_ble.get("ble_connected") is False and post_ble.get("ble_advertising") is True:
                    break
                time.sleep(0.5)
            report["checks"]["post_disconnect_ble_status"] = post_ble
            assert post_ble.get("ble_advertising") is True, f"Advertising not resumed: {post_ble}"

    OUT_PATH.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(
        f"BLE_WEB ALL CHECKS PASSED -> port={port}, fw={ping_res['fw']}, "
        f"slot1={cfg['ble_name']} ({cfg['slots'][0]['ble_addr']}), mode={cfg['hid_pointer_mode']}, "
        f"wifi_aps={wscan['total_found']}, advertising={post_ble.get('ble_advertising')}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
