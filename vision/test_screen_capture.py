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
from vision.headless_airplay import build_uxplay_command
from vision.monitor_server import is_loopback_address, start_monitor_thread
from vision.screen_capture import (
    capture_live_frame,
    capture_window,
    crop_black_borders,
    find_adb,
    list_android_devices,
)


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


if __name__ == "__main__":
    unittest.main()
