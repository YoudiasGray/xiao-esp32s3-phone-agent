"""Unit tests for Web remote-control keyboard/mouse HID passthrough."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from vision.monitor_server import _MonitorHidBridge, start_monitor_thread  # noqa: E402


class _FakeSerialClient:
    def __init__(self, log: list[str]) -> None:
        self.log = log
        self.open_count = 0
        self.close_count = 0
        self.requests: list[tuple[str, dict]] = []
        self.timeouts: list[float] = []
        self._ser = type("_Ser", (), {"is_open": True})()

    def open(self) -> None:
        self.open_count += 1
        self.log.append("open")

    def close(self) -> None:
        self.close_count += 1
        self._ser.is_open = False
        self.log.append("close")

    def request(self, cmd: str, timeout: float = 6.0, **params: object) -> dict:
        self.requests.append((cmd, dict(params)))
        self.timeouts.append(timeout)
        self.log.append(f"req:{cmd}")
        return {"ok": True, "cmd": cmd, **params}


class RemoteHidTests(unittest.TestCase):
    def _post(self, base: str, path: str, body: dict) -> tuple[int, dict]:
        req = urllib.request.Request(
            base + path,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def test_remote_hid_endpoints_validation_and_html(self) -> None:
        calls: list[dict] = []

        def fake_hid(payload: dict) -> dict:
            calls.append(payload)
            return {"ok": True, "echo": payload}

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            srv = start_monitor_thread(
                host="127.0.0.1",
                port=0,
                live_dir=tmp_path / "live",
                log_dir=tmp_path / "logs",
                settings_path=tmp_path / "logs" / "platform_settings.json",
                hid_fn=fake_hid,
            )
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            try:
                with urllib.request.urlopen(base + "/", timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    html = resp.read().decode("utf-8")
                    self.assertIn("remoteToggleBtn", html)
                    self.assertIn("remoteKeyPad", html)
                    self.assertIn("/api/remote/hid", html)
                    self.assertIn("Ctrl+Shift+Esc", html)

                code, d_tap = self._post(
                    base, "/api/remote/hid", {"action": "tap", "x": 0.0, "y": 1.4}
                )
                self.assertEqual(code, 200)
                self.assertTrue(d_tap["ok"])
                self.assertEqual(calls[-1]["cmd"], "tap")
                self.assertEqual(calls[-1]["x"], 0.0)
                self.assertEqual(calls[-1]["y"], 1.0)

                code, d_key = self._post(
                    base,
                    "/api/remote/hid",
                    {"action": "key_tap", "key": " ", "mods": ["cmd", "bad", "CMD"]},
                )
                self.assertEqual(code, 200)
                self.assertTrue(d_key["ok"])
                self.assertEqual(calls[-1], {"cmd": "key_tap", "key": "SPACE", "mods": ["CMD"]})

                code, d_txt = self._post(
                    base, "/api/remote/hid", {"action": "key_text", "text": "hello"}
                )
                self.assertEqual(code, 200)
                self.assertTrue(d_txt["ok"])
                self.assertEqual(calls[-1], {"cmd": "key_text", "text": "hello"})

                code, d_sw = self._post(
                    base,
                    "/api/remote/hid",
                    {"action": "swipe", "x1": 0.2, "y1": 0.8, "x2": 0.2, "y2": 0.2, "duration_ms": 250},
                )
                self.assertEqual(code, 200)
                self.assertTrue(d_sw["ok"])
                self.assertEqual(calls[-1]["cmd"], "swipe")

                code, bad_act = self._post(base, "/api/remote/hid", {"action": "reboot"})
                self.assertEqual(code, 400)
                self.assertEqual(bad_act["error"], "unsupported_action")

                code, bad_key = self._post(base, "/api/remote/hid", {"action": "key_tap", "key": ""})
                self.assertEqual(code, 400)
                self.assertEqual(bad_key["error"], "missing_key")

                code, bad_txt = self._post(base, "/api/remote/hid", {"action": "key_text", "text": ""})
                self.assertEqual(code, 400)
                self.assertEqual(bad_txt["error"], "missing_text")

                code, d_rel = self._post(base, "/api/remote/release", {})
                self.assertEqual(code, 200)
                self.assertTrue(d_rel["released"])
            finally:
                srv.shutdown()
                srv.server_close()

    def test_remote_hid_blocks_non_loopback_clients(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            srv = start_monitor_thread(
                host="127.0.0.1",
                port=0,
                live_dir=tmp_path / "live",
                log_dir=tmp_path / "logs",
                settings_path=tmp_path / "logs" / "platform_settings.json",
                lan_enabled=True,
                hid_fn=lambda p: {"ok": True},
            )
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            try:
                with mock.patch("vision.monitor_server.is_loopback_address", return_value=False):
                    c1, d1 = self._post(base, "/api/remote/hid", {"action": "mouse_goto", "x": 0.5, "y": 0.5})
                    c2, d2 = self._post(base, "/api/remote/release", {})
                    self.assertEqual(c1, 403)
                    self.assertEqual(d1["error"], "localhost_only")
                    self.assertEqual(c2, 403)
                    self.assertEqual(d2["error"], "localhost_only")
            finally:
                srv.shutdown()
                srv.server_close()

    def test_monitor_hid_bridge_reuses_and_auto_releases(self) -> None:
        events: list[str] = []
        created: list[_FakeSerialClient] = []

        def factory() -> _FakeSerialClient:
            cli = _FakeSerialClient(events)
            created.append(cli)
            return cli

        bridge = _MonitorHidBridge(idle_close_sec=0.15, client_factory=factory)
        try:
            r1 = bridge.execute("key_tap", key="a")
            r2 = bridge.execute("key_tap", key="b")
            self.assertTrue(r1["ok"] and r2["ok"])
            self.assertEqual(len(created), 1)
            self.assertEqual(events, ["open", "req:key_tap", "req:key_tap"])

            time.sleep(0.30)
            self.assertEqual(created[0].close_count, 1)

            r3 = bridge.execute("mouse_goto", x=0.5, y=0.5)
            self.assertTrue(r3["ok"])
            self.assertEqual(len(created), 2)

            r4 = bridge.execute("key_text", text="ClipPull", timeout=25.0)
            self.assertTrue(r4["ok"])
            self.assertEqual(r4["text"], "ClipPull")
            self.assertNotIn("timeout", r4)
            self.assertEqual(created[1].timeouts[-1], 25.0)

            bridge.release()
            self.assertEqual(created[1].close_count, 1)
        finally:
            bridge.release()


if __name__ == "__main__":
    unittest.main()
