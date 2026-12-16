"""Unit and live-window tests for vision.screen_capture."""

from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock

from PIL import Image, ImageDraw

try:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QPainter
    from PySide6.QtWidgets import QApplication, QWidget

    HAS_PYSIDE6 = True
except ImportError:
    Qt = None  # type: ignore[assignment]
    QColor = None  # type: ignore[assignment]
    QPainter = None  # type: ignore[assignment]
    QApplication = None  # type: ignore[assignment]
    QWidget = object  # type: ignore[assignment,misc]
    HAS_PYSIDE6 = False

from vision import monitor_server
from mcp_server.settings_store import PlatformSettingsStore
from vision.headless_airplay import build_uxplay_command
from vision.monitor_server import is_loopback_address, start_monitor_thread
from vision.screen_capture import (
    capture_live_frame,
    capture_window,
    crop_black_borders,
    find_adb,
    list_android_devices,
)
from vision.scroll_capture import scroll_capture_series


class _SelfTestWindow(QWidget):
    """Fixed-size black window with a centered bright rectangle for capture testing."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("XIAO-Vision-SelfTest")
        self.setFixedSize(480, 360)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.fillRect(0, 0, self.width(), self.height(), Qt.GlobalColor.black)
        painter.fillRect(120, 30, 240, 300, QColor(40, 220, 120))
        painter.end()


class ScreenCaptureTests(unittest.TestCase):
    def test_crop_black_borders_letterbox(self) -> None:
        img = Image.new("RGB", (1280, 720), (0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.rectangle([475, 10, 804, 709], fill=(220, 80, 40))

        cropped, crop_box = crop_black_borders(img)
        self.assertEqual(cropped.size, (330, 700))
        self.assertEqual(crop_box, [475, 10, 330, 700])

    def test_crop_black_borders_all_black_safe(self) -> None:
        img = Image.new("RGB", (640, 480), (0, 0, 0))
        cropped, crop_box = crop_black_borders(img)
        self.assertEqual(cropped.size, (640, 480))
        self.assertEqual(crop_box, [0, 0, 640, 480])

    def test_adb_discovery_and_list(self) -> None:
        adb_path = find_adb()
        self.assertTrue(adb_path is None or isinstance(adb_path, str))
        devices = list_android_devices()
        self.assertIsInstance(devices, list)

    @unittest.skipUnless(sys.platform == "win32" and HAS_PYSIDE6, "Requires Windows desktop and PySide6")
    def test_live_win32_window_capture_and_autocrop(self) -> None:
        app = QApplication.instance() or QApplication([])
        widget = _SelfTestWindow()
        with tempfile.TemporaryDirectory() as tmpdir:
            temp_png = Path(tmpdir) / "selftest.png"
            try:
                widget.show()
                widget.raise_()
                widget.repaint()
                for _ in range(10):
                    app.processEvents()
                    time.sleep(0.05)

                result = capture_window(
                    title_pattern="XIAO-Vision-SelfTest",
                    auto_crop=True,
                    out_path=str(temp_png),
                )
            finally:
                widget.close()
                app.processEvents()

            self.assertTrue(result.ok, msg=f"capture_window failed: {result.error}")
            self.assertTrue(temp_png.exists())
            self.assertLessEqual(abs(result.width - 240), 6)
            self.assertLessEqual(abs(result.height - 300), 6)

    def test_live_frame_skips_truncated_and_picks_complete_jpeg(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            live_dir = Path(tmpdir)
            valid_jpg = live_dir / "frame_00001.jpg"
            truncated_jpg = live_dir / "frame_00002.jpg"
            out_png = live_dir / "out.png"

            img = Image.new("RGB", (400, 600), (0, 0, 0))
            draw = ImageDraw.Draw(img)
            draw.rectangle([50, 20, 349, 579], fill=(30, 140, 240))
            img.save(valid_jpg, format="JPEG", quality=95)

            raw_bytes = valid_jpg.read_bytes()
            truncated_jpg.write_bytes(raw_bytes[:-10])
            now = time.time()
            os.utime(valid_jpg, (now - 1, now - 1))
            os.utime(truncated_jpg, (now, now))

            res = capture_live_frame(
                live_dir=live_dir, max_age_sec=30.0, auto_crop=True, out_path=str(out_png)
            )
            self.assertTrue(res.ok, msg=res.error)
            self.assertEqual(res.source, "live_frame")
            self.assertTrue(out_png.exists())
            self.assertLessEqual(abs(res.width - 300), 4)
            self.assertLessEqual(abs(res.height - 560), 4)

    def test_live_frame_rejects_stale(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            live_dir = Path(tmpdir)
            stale_jpg = live_dir / "frame_00001.jpg"
            Image.new("RGB", (200, 300), (60, 180, 90)).save(stale_jpg, format="JPEG")
            old = time.time() - 120
            os.utime(stale_jpg, (old, old))

            res = capture_live_frame(live_dir=live_dir, max_age_sec=30.0)
            self.assertFalse(res.ok)
            self.assertIn("stale", res.error.lower())

    def test_headless_airplay_uses_reconnect_safe_vs_pipeline(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cmd = build_uxplay_command(
                name="XIAO-Phone-Agent",
                fps=4,
                quality=90,
                live_dir=Path(tmpdir),
                max_files=4,
                uxplay_path="/usr/bin/uxplay",
                decoder="avdec_h264",
            )
            self.assertIn("-vsync", cmd)
            self.assertEqual(cmd[cmd.index("-vsync") + 1], "no")
            self.assertIn("-fps", cmd)
            self.assertEqual(cmd[cmd.index("-fps") + 1], "4")
            self.assertIn("-vd", cmd)
            self.assertEqual(cmd[cmd.index("-vd") + 1], "avdec_h264")
            self.assertNotIn("-vrtp", cmd)
            self.assertIn("-vs", cmd)
            vs = cmd[cmd.index("-vs") + 1]
            self.assertNotIn("videorate", vs)
            self.assertTrue(vs.startswith("jpegenc quality=90"))
            self.assertIn("multifilesink location=", vs)
            self.assertIn("max-files=4", vs)

    def test_is_loopback_address(self) -> None:
        self.assertTrue(is_loopback_address("127.0.0.1"))
        self.assertTrue(is_loopback_address("::1"))
        self.assertTrue(is_loopback_address("::ffff:127.0.0.1"))
        self.assertFalse(is_loopback_address("192.168.1.50"))
        self.assertFalse(is_loopback_address("10.0.0.2"))
        self.assertFalse(is_loopback_address("not-an-ip"))

    def test_monitor_lan_token_and_runtime_toggle(self) -> None:
        def _req(port: int, method: str, path: str, headers=None, body: bytes | None = None):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                conn.request(method, path, body=body, headers=headers or {})
                resp = conn.getresponse()
                data = resp.read()
                return resp.status, dict(resp.getheaders()), data
            finally:
                conn.close()

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            srv = start_monitor_thread(
                host="127.0.0.1",
                port=0,
                live_dir=tmp / "live",
                log_dir=tmp / "logs",
                token="lan-secret-999",
                lan_enabled=True,
            )
            port = srv.server_address[1]
            try:
                # 1. Loopback accesses HTML & API directly without token.
                st, _, _ = _req(port, "GET", "/")
                self.assertEqual(st, 200)
                st, _, body = _req(port, "GET", "/api/latest")
                self.assertEqual(st, 200)
                self.assertTrue(json.loads(body)["monitor"]["is_localhost"])

                # 2. Simulated LAN client auth & gate checks.
                with mock.patch.object(monitor_server, "is_loopback_address", return_value=False):
                    st, _, _ = _req(port, "GET", "/")
                    self.assertEqual(st, 401)
                    st, _, _ = _req(port, "GET", "/api/latest")
                    self.assertEqual(st, 401)
                    st, _, _ = _req(port, "GET", "/?token=wrong")
                    self.assertEqual(st, 401)

                    st, hdrs, _ = _req(port, "GET", "/?token=lan-secret-999")
                    self.assertEqual(st, 302)
                    set_cookie = next((v for k, v in hdrs.items() if k.lower() == "set-cookie"), "")
                    self.assertIn("xiao_monitor_token=lan-secret-999", set_cookie)

                    st, _, _ = _req(
                        port, "GET", "/api/latest", headers={"Cookie": "xiao_monitor_token=lan-secret-999"}
                    )
                    self.assertEqual(st, 200)
                    st, _, _ = _req(
                        port, "GET", "/api/latest", headers={"X-Monitor-Token": "lan-secret-999"}
                    )
                    self.assertEqual(st, 200)

                    # LAN client cannot toggle LAN switch.
                    st, _, body = _req(
                        port,
                        "POST",
                        "/api/lan_access",
                        headers={"Content-Type": "application/json"},
                        body=b'{"enabled": false}',
                    )
                    self.assertEqual(st, 403)
                    self.assertEqual(json.loads(body)["error"], "localhost_only")

                # 3. Localhost disables LAN access -> LAN rejected even with valid token, localhost still 200.
                st, _, body = _req(
                    port,
                    "POST",
                    "/api/lan_access",
                    headers={"Content-Type": "application/json"},
                    body=b'{"enabled": false}',
                )
                self.assertEqual(st, 200)
                self.assertFalse(json.loads(body)["lan_enabled"])

                st, _, _ = _req(port, "GET", "/api/latest")
                self.assertEqual(st, 200)

                with mock.patch.object(monitor_server, "is_loopback_address", return_value=False):
                    st, _, _ = _req(port, "GET", "/")
                    self.assertEqual(st, 403)
                    st, _, body = _req(
                        port, "GET", "/api/latest", headers={"X-Monitor-Token": "lan-secret-999"}
                    )
                    self.assertEqual(st, 403)
                    self.assertEqual(json.loads(body)["error"], "lan_access_disabled")

                # 4. Localhost re-enables LAN access -> LAN works again with valid token.
                st, _, body = _req(
                    port,
                    "POST",
                    "/api/lan_access",
                    headers={"Content-Type": "application/json"},
                    body=b'{"enabled": true}',
                )
                self.assertEqual(st, 200)
                self.assertTrue(json.loads(body)["lan_enabled"])

                with mock.patch.object(monitor_server, "is_loopback_address", return_value=False):
                    st, _, _ = _req(
                        port, "GET", "/api/latest", headers={"X-Monitor-Token": "lan-secret-999"}
                    )
                    self.assertEqual(st, 200)
            finally:
                srv.shutdown()
                srv.server_close()

    @staticmethod
    def _build_synthetic_strip(width: int = 400, total_height: int = 2400) -> Image.Image:
        strip = Image.new("RGB", (width, total_height), (245, 245, 245))
        draw = ImageDraw.Draw(strip)
        row_h = 40
        for idx, y in enumerate(range(0, total_height, row_h)):
            bg = (225 - (idx * 13) % 80, 230 - (idx * 17) % 80, 235 - (idx * 19) % 80)
            draw.rectangle([16, y + 4, width - 36, y + row_h - 4], fill=bg, outline=(120, 120, 120))
            draw.text((26, y + 14), f"ROW-{idx:03d}-{(idx * 97) % 899:03d}", fill=(15, 15, 15))
            # Unique multi-block signature per row so every row is visually distinct.
            for bit in range(5):
                bx = 160 + bit * 38
                if (idx >> bit) & 1:
                    draw.rectangle([bx, y + 9, bx + 26, y + row_h - 9], fill=(25, 60 + bit * 25, 180 - bit * 20))
                else:
                    draw.ellipse([bx + 6, y + 14, bx + 20, y + 26], fill=(210 - bit * 20, 70, 50))
        return strip

    @staticmethod
    def _render_viewport(
        strip: Image.Image, offset_y: int, tick: int, vw: int = 400, vh: int = 800
    ) -> Image.Image:
        crop = strip.crop((0, offset_y, vw, offset_y + vh)).copy()
        draw = ImageDraw.Draw(crop)
        # Dynamic top status bar (within top_ignore=0.10 -> 80px)
        draw.rectangle([0, 0, vw, 79], fill=(20, 24, 32))
        draw.rectangle([20 + (tick * 17) % 200, 20, 60 + (tick * 17) % 200, 50], fill=(250, 200, 40))
        # Fixed bottom search/home bar (within bottom_ignore=0.14 -> 112px)
        draw.rectangle([0, vh - 112, vw, vh], fill=(28, 30, 36))
        draw.rectangle([120, vh - 24, 280, vh - 16], fill=(200, 200, 200))
        # Fixed right index scrubber (within right_ignore=0.06 -> 24px)
        draw.rectangle([vw - 24, 80, vw, vh - 112], fill=(210, 210, 210))
        return crop

    def test_scroll_capture_series_normal_pagination_stops_at_bottom(self) -> None:
        strip = self._build_synthetic_strip(width=400, total_height=1800)
        max_offset = 1800 - 800
        state = {"offset": 0, "tick": 0}

        def _cap() -> Image.Image:
            state["tick"] += 1
            return self._render_viewport(strip, state["offset"], state["tick"])

        def _swp(x1: float, y1: float, x2: float, y2: float, duration_ms: int = 420, hold_end_ms: int = 150):
            # Middle band height is 608px; 420px step preserves ~31% overlap.
            delta = 420 if y1 > y2 else -200
            state["offset"] = max(0, min(max_offset, state["offset"] + delta))
            return {"ok": True, "offset": state["offset"]}

        with tempfile.TemporaryDirectory() as tmpdir:
            batch_dir = Path(tmpdir) / "batch_normal"
            res = scroll_capture_series(
                out_dir=batch_dir,
                note="normal list pagination",
                max_pages=10,
                settle_sec=0.0,
                capture_fn=_cap,
                swipe_fn=_swp,
                sleep_fn=lambda _: None,
            )
            self.assertTrue(res["ok"])
            self.assertTrue(res["bottom_reached"])
            self.assertIn("stagnant", res["bottom_reason"])
            self.assertEqual(res["backtrack_count"], 0)
            self.assertEqual(res["page_count"], 4)  # offsets: 0, 420, 840, 1000

            manifest_path = Path(res["manifest_path"])
            self.assertTrue(manifest_path.is_file())
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(manifest["note"], "normal list pagination")
            self.assertEqual(manifest["page_count"], 4)
            self.assertTrue(manifest["bottom_reached"])
            for idx, page in enumerate(manifest["pages"], start=1):
                self.assertEqual(page["filename"], f"page_{idx:03d}.png")
                self.assertTrue((batch_dir / page["filename"]).is_file())
                self.assertFalse(page["is_backtrack"])
                if idx > 1:
                    self.assertGreaterEqual(page["overlap_ratio"], 0.08)

    def test_scroll_capture_series_overshoot_triggers_backtrack(self) -> None:
        strip = self._build_synthetic_strip(width=400, total_height=2600)
        max_offset = 2600 - 800
        state = {"offset": 0, "tick": 0, "swipes": 0}

        def _cap() -> Image.Image:
            state["tick"] += 1
            return self._render_viewport(strip, state["offset"], state["tick"])

        def _swp(x1: float, y1: float, x2: float, y2: float, duration_ms: int = 420, hold_end_ms: int = 150):
            state["swipes"] += 1
            if y1 > y2:
                # First forward swipe deliberately overshoots past 608px middle band -> 0% overlap.
                step = 740 if state["swipes"] == 1 else 420
                state["offset"] = min(max_offset, state["offset"] + step)
            else:
                # Backtrack swipe recovers missed rows by pulling back 420px.
                state["offset"] = max(0, state["offset"] - 420)
            return {"ok": True, "offset": state["offset"]}

        with tempfile.TemporaryDirectory() as tmpdir:
            batch_dir = Path(tmpdir) / "batch_overshoot"
            res = scroll_capture_series(
                out_dir=batch_dir,
                note="overshoot recovery",
                max_pages=12,
                min_overlap_ratio=0.08,
                max_backtracks=2,
                settle_sec=0.0,
                capture_fn=_cap,
                swipe_fn=_swp,
                sleep_fn=lambda _: None,
            )
            self.assertTrue(res["ok"])
            self.assertTrue(res["bottom_reached"])
            self.assertGreaterEqual(res["backtrack_count"], 1)

            manifest = json.loads(Path(res["manifest_path"]).read_text(encoding="utf-8"))
            pages = manifest["pages"]
            self.assertTrue(pages[1].get("overshoot_detected"))
            self.assertLess(pages[1]["overlap_ratio"], 0.08)
            backtrack_pages = [p for p in pages if p.get("is_backtrack")]
            self.assertEqual(len(backtrack_pages), res["backtrack_count"])
            self.assertGreaterEqual(backtrack_pages[0]["overlap_ratio"], 0.08)
            for p in pages:
                self.assertTrue((batch_dir / p["filename"]).is_file())

    def test_platform_settings_store_clamp_persist_and_reset(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "platform_settings.json"
            store = PlatformSettingsStore(settings_path=cfg_path)

            defaults = store.get()
            self.assertTrue(defaults["keep_awake"]["enabled"])
            self.assertTrue(defaults["keep_awake"]["auto_on_session"])
            self.assertEqual(defaults["keep_awake"]["interval_sec"], 8)
            self.assertEqual(defaults["keep_awake"]["ttl_sec"], 0)
            self.assertEqual(defaults["hid"]["swipe_hold_end_ms"], 120)
            self.assertEqual(defaults["scroll_capture"]["max_pages"], 30)
            self.assertEqual(defaults["monitor"]["refresh_ms"], 700)

            updated = store.update(
                {
                    "keep_awake": {
                        "enabled": "true",
                        "auto_on_session": False,
                        "interval_sec": 1,
                        "ttl_sec": 999999,
                        "jitter": 500,
                    },
                    "hid": {
                        "tap_wake_nudge": False,
                        "tap_pre_delay_ms": 999,
                        "tap_hold_ms": 2,
                        "swipe_hold_end_ms": -50,
                    },
                    "scroll_capture": {
                        "step_ratio": 0.99,
                        "duration_ms": 50,
                        "settle_sec": 9.5,
                        "min_overlap_ratio": 0.001,
                        "max_pages": 500,
                    },
                    "monitor": {
                        "refresh_ms": 100,
                        "show_overlay_default": False,
                    },
                }
            )
            self.assertTrue(cfg_path.is_file())
            self.assertTrue(updated["keep_awake"]["enabled"])
            self.assertFalse(updated["keep_awake"]["auto_on_session"])
            self.assertEqual(updated["keep_awake"]["interval_sec"], 5)
            self.assertEqual(updated["keep_awake"]["ttl_sec"], 86400)
            self.assertEqual(updated["keep_awake"]["jitter"], 256)

            self.assertFalse(updated["hid"]["tap_wake_nudge"])
            self.assertEqual(updated["hid"]["tap_pre_delay_ms"], 500)
            self.assertEqual(updated["hid"]["tap_hold_ms"], 15)
            self.assertEqual(updated["hid"]["swipe_hold_end_ms"], 0)

            self.assertEqual(updated["scroll_capture"]["step_ratio"], 0.75)
            self.assertEqual(updated["scroll_capture"]["duration_ms"], 150)
            self.assertEqual(updated["scroll_capture"]["settle_sec"], 3.0)
            self.assertEqual(updated["scroll_capture"]["min_overlap_ratio"], 0.02)
            self.assertEqual(updated["scroll_capture"]["max_pages"], 100)

            self.assertEqual(updated["monitor"]["refresh_ms"], 250)
            self.assertFalse(updated["monitor"]["show_overlay_default"])

            # Re-open from disk to confirm persistence
            store2 = PlatformSettingsStore(settings_path=cfg_path)
            self.assertEqual(store2.get(), updated)

            reset_cfg = store2.reset()
            self.assertEqual(reset_cfg, defaults)
            self.assertEqual(store.get(), defaults)

    def test_monitor_settings_page_and_api_localhost_only(self) -> None:
        def _req(port: int, method: str, path: str, headers=None, body: bytes | None = None):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                conn.request(method, path, body=body, headers=headers or {})
                resp = conn.getresponse()
                return resp.status, dict(resp.getheaders()), resp.read()
            finally:
                conn.close()

        sync_calls: list[dict] = []

        def _fake_apply(payload: dict) -> dict:
            sync_calls.append(payload)
            return {"ok": True, "synced": True}

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            srv = start_monitor_thread(
                host="127.0.0.1",
                port=0,
                live_dir=tmp / "live",
                log_dir=tmp / "logs",
                token="cfg-secret",
                lan_enabled=True,
                settings_path=tmp / "platform_settings.json",
                apply_device_fn=_fake_apply,
            )
            port = srv.server_address[1]
            try:
                # 1. Localhost GET /settings & GET /api/settings & GET /api/latest
                st, _, html_body = _req(port, "GET", "/settings")
                self.assertEqual(st, 200)
                self.assertIn("平台设置", html_body.decode("utf-8"))

                st, _, raw = _req(port, "GET", "/api/settings")
                self.assertEqual(st, 200)
                s_data = json.loads(raw)
                self.assertTrue(s_data["ok"])
                self.assertTrue(s_data["settings"]["keep_awake"]["enabled"])
                self.assertEqual(s_data["settings"]["keep_awake"]["interval_sec"], 8)
                self.assertEqual(s_data["settings"]["keep_awake"]["ttl_sec"], 0)

                st, _, latest_raw = _req(port, "GET", "/api/latest")
                self.assertEqual(st, 200)
                self.assertIn("settings", json.loads(latest_raw))

                # 2. Localhost POST /api/settings with apply_to_device=True
                patch_body = json.dumps(
                    {
                        "apply_to_device": True,
                        "settings": {
                            "keep_awake": {"interval_sec": 25},
                            "hid": {"swipe_hold_end_ms": 180},
                            "monitor": {"refresh_ms": 900},
                        },
                    }
                ).encode("utf-8")
                st, _, raw = _req(
                    port,
                    "POST",
                    "/api/settings",
                    headers={"Content-Type": "application/json"},
                    body=patch_body,
                )
                self.assertEqual(st, 200)
                resp_json = json.loads(raw)
                self.assertEqual(resp_json["settings"]["keep_awake"]["interval_sec"], 25)
                self.assertEqual(resp_json["settings"]["hid"]["swipe_hold_end_ms"], 180)
                self.assertEqual(resp_json["settings"]["monitor"]["refresh_ms"], 900)
                self.assertTrue(resp_json["device_sync"]["ok"])
                self.assertEqual(len(sync_calls), 1)

                # 3. Localhost POST /api/keep_awake
                st, _, raw = _req(
                    port,
                    "POST",
                    "/api/keep_awake",
                    headers={"Content-Type": "application/json"},
                    body=json.dumps({"enabled": True, "jitter": 64}).encode("utf-8"),
                )
                self.assertEqual(st, 200)
                ka_resp = json.loads(raw)
                self.assertTrue(ka_resp["keep_awake"]["enabled"])
                self.assertEqual(ka_resp["keep_awake"]["jitter"], 64)
                self.assertEqual(len(sync_calls), 2)

                # 4. Simulated LAN client: GET /api/settings allowed with token, POST blocked with 403 localhost_only
                with mock.patch.object(monitor_server, "is_loopback_address", return_value=False):
                    st, _, _ = _req(port, "GET", "/settings")
                    self.assertEqual(st, 401)
                    st, _, _ = _req(
                        port, "GET", "/api/settings", headers={"X-Monitor-Token": "cfg-secret"}
                    )
                    self.assertEqual(st, 200)

                    st, _, raw = _req(
                        port,
                        "POST",
                        "/api/settings",
                        headers={"Content-Type": "application/json", "X-Monitor-Token": "cfg-secret"},
                        body=b'{"reset":true}',
                    )
                    self.assertEqual(st, 403)
                    self.assertEqual(json.loads(raw)["error"], "localhost_only")

                    st, _, raw = _req(
                        port,
                        "POST",
                        "/api/keep_awake",
                        headers={"Content-Type": "application/json", "X-Monitor-Token": "cfg-secret"},
                        body=b'{"enabled":false}',
                    )
                    self.assertEqual(st, 403)
                    self.assertEqual(json.loads(raw)["error"], "localhost_only")

                # 5. Localhost reset restores defaults
                st, _, raw = _req(
                    port,
                    "POST",
                    "/api/settings",
                    headers={"Content-Type": "application/json"},
                    body=b'{"reset":true}',
                )
                self.assertEqual(st, 200)
                reset_ka = json.loads(raw)["settings"]["keep_awake"]
                self.assertTrue(reset_ka["enabled"])
                self.assertEqual(reset_ka["interval_sec"], 8)
                self.assertEqual(reset_ka["ttl_sec"], 0)
            finally:
                srv.shutdown()
                srv.server_close()

    def test_monitor_device_sync_pull_push_and_offline_status(self) -> None:
        def _req(port: int, method: str, path: str, headers=None, body: bytes | None = None):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                conn.request(method, path, body=body, headers=headers or {})
                resp = conn.getresponse()
                return resp.status, dict(resp.getheaders()), resp.read()
            finally:
                conn.close()

        chip_state = {
            "ok": True,
            "ble_connected": True,
            "keep_awake_enabled": True,
            "keep_awake_interval_sec": 22,
            "keep_awake_ttl_sec": 0,
            "keep_awake_jitter": 64,
            "keep_awake_pulses": 12,
            "keep_awake_remaining_sec": 0,
            "hid_tap_wake_nudge": False,
            "hid_tap_pre_delay_ms": 95,
            "hid_tap_hold_ms": 60,
            "hid_swipe_hold_end_ms": 150,
        }
        apply_calls: list[dict] = []
        fail_apply = False

        def _fake_read() -> dict:
            return dict(chip_state)

        def _fake_apply(payload: dict) -> dict:
            apply_calls.append(payload)
            if fail_apply:
                return {"ok": False, "error": "serial_disconnected"}
            ka = payload["settings"]["keep_awake"]
            clamped_int = max(5, min(300, int(ka["interval_sec"])))
            chip_state["keep_awake_enabled"] = bool(ka["enabled"])
            chip_state["keep_awake_interval_sec"] = clamped_int
            chip_state["keep_awake_ttl_sec"] = int(ka["ttl_sec"])
            chip_state["keep_awake_jitter"] = int(ka["jitter"])
            return {
                "ok": True,
                "keep_awake": {
                    "ok": True,
                    "persisted": bool(payload.get("persist")),
                    "keep_awake_enabled": chip_state["keep_awake_enabled"],
                    "keep_awake_interval_sec": chip_state["keep_awake_interval_sec"],
                    "keep_awake_ttl_sec": chip_state["keep_awake_ttl_sec"],
                    "keep_awake_jitter": chip_state["keep_awake_jitter"],
                },
            }

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            cfg_path = tmp / "platform_settings.json"
            PlatformSettingsStore(settings_path=cfg_path).update(
                {
                    "keep_awake": {"enabled": False, "auto_on_session": False, "ttl_sec": 120},
                    "recovery": {"airplay_target_name": "Custom-AirPlay"},
                }
            )
            srv = start_monitor_thread(
                host="127.0.0.1",
                port=0,
                live_dir=tmp / "live",
                log_dir=tmp / "logs",
                settings_path=cfg_path,
                apply_device_fn=_fake_apply,
                read_device_fn=_fake_read,
                auto_sync_device=True,
            )
            port = srv.server_address[1]
            try:
                # 1. Wait briefly for startup auto_sync_device thread to pull NVS state
                deadline = time.time() + 2.0
                s_data = {}
                while time.time() < deadline:
                    st, _, raw = _req(port, "GET", "/api/settings")
                    self.assertEqual(st, 200)
                    s_data = json.loads(raw)
                    if (s_data.get("device_sync") or {}).get("ok"):
                        break
                    time.sleep(0.05)

                self.assertTrue(s_data["device_sync"]["ok"])
                self.assertTrue(s_data["device_sync"]["in_sync"])
                self.assertTrue(s_data["settings"]["keep_awake"]["enabled"])
                self.assertEqual(s_data["settings"]["keep_awake"]["interval_sec"], 22)
                self.assertEqual(s_data["settings"]["keep_awake"]["ttl_sec"], 0)
                self.assertFalse(s_data["settings"]["hid"]["tap_wake_nudge"])
                # PC-only fields preserved
                self.assertFalse(s_data["settings"]["keep_awake"]["auto_on_session"])
                self.assertEqual(
                    s_data["settings"]["recovery"]["airplay_target_name"], "Custom-AirPlay"
                )

                # 2. Chip changes externally -> GET /api/settings?refresh_device=1 pulls update
                chip_state["keep_awake_interval_sec"] = 30
                st, _, raw = _req(port, "GET", "/api/settings?refresh_device=1")
                self.assertEqual(st, 200)
                refreshed = json.loads(raw)
                self.assertEqual(refreshed["settings"]["keep_awake"]["interval_sec"], 30)
                self.assertTrue(refreshed["monitor"]["device_sync"]["in_sync"])

                # 3. POST /api/keep_awake defaults persist=True and reconciles chip response
                st, _, raw = _req(
                    port,
                    "POST",
                    "/api/keep_awake",
                    headers={"Content-Type": "application/json"},
                    body=json.dumps({"enabled": True, "interval_sec": 15}).encode("utf-8"),
                )
                self.assertEqual(st, 200)
                ka_resp = json.loads(raw)
                self.assertTrue(apply_calls[-1]["persist"])
                self.assertTrue(ka_resp["device_sync"]["ok"])
                self.assertTrue(ka_resp["monitor"]["device_sync"]["in_sync"])
                self.assertEqual(ka_resp["keep_awake"]["interval_sec"], 15)

                # 4. Offline chip write marks device_sync.in_sync = False
                fail_apply = True
                st, _, raw = _req(
                    port,
                    "POST",
                    "/api/keep_awake",
                    headers={"Content-Type": "application/json"},
                    body=json.dumps({"enabled": False}).encode("utf-8"),
                )
                self.assertEqual(st, 200)
                off_resp = json.loads(raw)
                self.assertFalse(off_resp["device_sync"]["ok"])
                self.assertFalse(off_resp["monitor"]["device_sync"]["in_sync"])
            finally:
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
