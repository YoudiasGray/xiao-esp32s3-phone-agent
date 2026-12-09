"""Unit and HTTP tests for Shared Text Clipboard Board (/clipboard & /api/slots)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from mcp_server.clipboard_store import (  # noqa: E402
    DEFAULT_PUSH_SLOT,
    MAX_CLIPBOARD_SLOTS,
    MAX_CLIPBOARD_TEXT_LEN,
    ClipboardStore,
)
from vision.monitor_server import (  # noqa: E402
    report_monitor_url_to_device,
    resolve_monitor_advertise_url,
    start_monitor_thread,
)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001,ANN201
        return None


class ClipboardBoardTests(unittest.TestCase):
    def _req(
        self,
        url: str,
        method: str = "GET",
        body: dict | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, bytes]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        hdrs = dict(headers or {})
        if data is not None:
            hdrs.setdefault("Content-Type", "application/json")
        r = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(r, timeout=5) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as err:
            return err.code, err.read()

    def test_clipboard_store_crud_and_truncation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "clipboard_slots.json"
            s1 = ClipboardStore(clipboard_path=path)
            s2 = ClipboardStore(clipboard_path=path)

            slots = s1.list_slots()
            self.assertEqual(len(slots), MAX_CLIPBOARD_SLOTS)
            self.assertTrue(all(item["content"] == "" for item in slots))

            res = s1.set_slot(2, "第一行中文\n第二行Hello")
            self.assertEqual(res["id"], 2)
            self.assertFalse(res["truncated"])
            self.assertEqual(s2.get_slot(2)["content"], "第一行中文\n第二行Hello")

            long_text = "x" * (MAX_CLIPBOARD_TEXT_LEN + 25)
            trunc = s1.set_slot(1, long_text)
            self.assertTrue(trunc["truncated"])
            self.assertEqual(len(trunc["content"]), MAX_CLIPBOARD_TEXT_LEN)

            s1.clear_slot(2)
            self.assertEqual(s2.get_slot(2)["content"], "")

            with self.assertRaises(ValueError):
                s1.get_slot(0)
            with self.assertRaises(ValueError):
                s1.set_slot(11, "x")

    def test_monitor_clipboard_page_and_rest_crud(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            srv = start_monitor_thread(
                host="127.0.0.1",
                port=0,
                live_dir=tmp_path / "live",
                log_dir=tmp_path / "logs",
                settings_path=tmp_path / "logs" / "platform_settings.json",
                clipboard_path=tmp_path / "logs" / "clipboard_slots.json",
            )
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            try:
                st, html_bytes = self._req(base + "/clipboard")
                html = html_bytes.decode("utf-8")
                self.assertEqual(st, 200)
                self.assertIn("共享文本剪贴板", html)
                self.assertIn("execCommand('copy')", html)

                msg = "你好，测试大段中文输入！\n第二行：https://example.com"
                st_put, raw_put = self._req(
                    base + "/api/slots/1",
                    method="PUT",
                    body={"content": msg},
                )
                self.assertEqual(st_put, 200)
                self.assertEqual(json.loads(raw_put)["slot"]["content"], msg)

                st_raw, txt_raw = self._req(base + "/api/slots/1/raw")
                self.assertEqual(st_raw, 200)
                self.assertEqual(txt_raw.decode("utf-8"), msg)

                st_post, raw_post = self._req(
                    base + "/api/slots/3",
                    method="POST",
                    body={"text": "slot-3-via-post"},
                )
                self.assertEqual(st_post, 200)
                self.assertEqual(json.loads(raw_post)["slot"]["content"], "slot-3-via-post")

                st_bad, _ = self._req(base + "/api/slots/99")
                self.assertEqual(st_bad, 400)

                st_del, _ = self._req(base + "/api/slots/1", method="DELETE")
                self.assertEqual(st_del, 200)
                _, after_raw = self._req(base + "/api/slots/1/raw")
                self.assertEqual(after_raw.decode("utf-8"), "")

                st_all, raw_all = self._req(
                    base + "/api/slots",
                    method="PUT",
                    body={"slots": ["A", "B"]},
                )
                self.assertEqual(st_all, 200)
                self.assertEqual(json.loads(raw_all)["texts"][:3], ["A", "B", ""])

                st_clr, raw_clr = self._req(base + "/api/slots", method="DELETE")
                self.assertEqual(st_clr, 200)
                self.assertTrue(all(t == "" for t in json.loads(raw_clr)["texts"]))
            finally:
                srv.shutdown()
                srv.server_close()

    def test_clipboard_lan_auth_and_redirect(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            srv = start_monitor_thread(
                host="127.0.0.1",
                port=0,
                live_dir=tmp_path / "live",
                log_dir=tmp_path / "logs",
                token="secret-tok",
                lan_enabled=False,
                settings_path=tmp_path / "logs" / "platform_settings.json",
                clipboard_path=tmp_path / "logs" / "clipboard_slots.json",
            )
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            try:
                with mock.patch("vision.monitor_server.is_loopback_address", return_value=False):
                    c_off, _ = self._req(base + "/api/slots/1", method="PUT", body={"content": "x"})
                    self.assertEqual(c_off, 403)

                    self._req(
                        base + "/api/lan_access",
                        method="POST",
                        body={"enabled": True},
                    )  # blocked for non-local
                # Enable LAN as localhost
                c_en, _ = self._req(base + "/api/lan_access", method="POST", body={"enabled": True})
                self.assertEqual(c_en, 200)

                with mock.patch("vision.monitor_server.is_loopback_address", return_value=False):
                    c_unauth, _ = self._req(base + "/api/slots/1", method="PUT", body={"content": "x"})
                    self.assertEqual(c_unauth, 401)

                    c_ok, raw_ok = self._req(
                        base + "/api/slots/1",
                        method="PUT",
                        body={"content": "lan-hello"},
                        headers={"Authorization": "Bearer secret-tok"},
                    )
                    self.assertEqual(c_ok, 200)
                    self.assertEqual(json.loads(raw_ok)["slot"]["content"], "lan-hello")

                    opener = urllib.request.build_opener(_NoRedirect)
                    try:
                        opener.open(base + "/clipboard?token=secret-tok", timeout=5)
                        self.fail("Expected 302 redirect preserving /clipboard location")
                    except urllib.error.HTTPError as redir:
                        self.assertEqual(redir.code, 302)
                        self.assertEqual(redir.headers.get("Location"), "/clipboard")
            finally:
                srv.shutdown()
                srv.server_close()

    def test_active_push_slot_and_push_endpoint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            clip_path = tmp_path / "logs" / "clipboard_slots.json"
            s1 = ClipboardStore(clipboard_path=clip_path)
            s2 = ClipboardStore(clipboard_path=clip_path)

            self.assertEqual(s1.get_active_push_slot_id(), DEFAULT_PUSH_SLOT)
            s1.set_slot(3, "槽位3固定文本")
            s1.set_active_push_slot(3)
            self.assertEqual(s2.get_active_push_slot_id(), 3)
            # set_slot / clear_slot must preserve active_push_slot
            s1.set_slot(1, "槽位1文本")
            s1.clear_slot(2)
            self.assertEqual(s2.get_active_push_slot_id(), 3)
            self.assertEqual(s2.get_active_slot()["slot"]["content"], "槽位3固定文本")

            with self.assertRaises(ValueError):
                s1.set_active_push_slot(0)
            with self.assertRaises(ValueError):
                s1.set_active_push_slot(11)

            hid_calls: list[dict] = []

            def fake_hid(payload: dict) -> dict:
                hid_calls.append(payload)
                return {"ok": True, "echo": payload}

            srv = start_monitor_thread(
                host="127.0.0.1",
                port=0,
                live_dir=tmp_path / "live",
                log_dir=tmp_path / "logs",
                token="tok-123",
                lan_enabled=True,
                settings_path=tmp_path / "logs" / "platform_settings.json",
                clipboard_path=clip_path,
                hid_fn=fake_hid,
            )
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            try:
                st_html, html_bytes = self._req(base + "/clipboard")
                self.assertEqual(st_html, 200)
                html = html_bytes.decode("utf-8")
                self.assertIn("推送到手机", html)
                self.assertIn("activeSlotBadge", html)
                self.assertIn("/api/clipboard/push", html)

                # GET /api/slots includes active_push_slot
                st_list, raw_list = self._req(base + "/api/slots")
                self.assertEqual(st_list, 200)
                self.assertEqual(json.loads(raw_list)["active_push_slot"], 3)

                # GET /api/slots/active & /raw
                st_act, raw_act = self._req(base + "/api/slots/active")
                self.assertEqual(st_act, 200)
                self.assertEqual(json.loads(raw_act)["slot"]["content"], "槽位3固定文本")
                st_act_raw, bytes_act_raw = self._req(base + "/api/slots/active/raw")
                self.assertEqual(st_act_raw, 200)
                self.assertEqual(bytes_act_raw.decode("utf-8"), "槽位3固定文本")

                # DELETE /api/slots/active is rejected
                st_del_act, _ = self._req(base + "/api/slots/active", method="DELETE")
                self.assertEqual(st_del_act, 400)

                # LAN PUT /api/slots/active with Bearer token
                with mock.patch("vision.monitor_server.is_loopback_address", return_value=False):
                    st_put_act, raw_put_act = self._req(
                        base + "/api/slots/active",
                        method="PUT",
                        body={"slot": 1},
                        headers={"Authorization": "Bearer tok-123"},
                    )
                    self.assertEqual(st_put_act, 200)
                    self.assertEqual(json.loads(raw_put_act)["active_push_slot"], 1)

                    # Non-loopback POST /api/clipboard/push must be blocked (localhost_only)
                    st_lan_push, raw_lan_push = self._req(
                        base + "/api/clipboard/push",
                        method="POST",
                        body={"slot": 1, "content": "x"},
                        headers={"Authorization": "Bearer tok-123"},
                    )
                    self.assertEqual(st_lan_push, 403)
                    self.assertEqual(json.loads(raw_lan_push)["error"], "localhost_only")

                # 1. Localhost push inline Chinese content to default slot 1 -> Spotlight sequence, no Cmd+V, no auto-clear
                hid_calls.clear()
                st_push1, raw_push1 = self._req(
                    base + "/api/clipboard/push",
                    method="POST",
                    body={
                        "content": "测试主动中文推送\n第二行",
                        "spotlight_wait_sec": 0,
                        "search_wait_sec": 0,
                        "ime_commit_wait_sec": 0,
                    },
                )
                self.assertEqual(st_push1, 200)
                d_push1 = json.loads(raw_push1)
                self.assertTrue(d_push1["ok"])
                self.assertEqual(d_push1["slot"], 1)
                self.assertEqual(d_push1["active_push_slot"], 1)
                self.assertEqual(
                    hid_calls,
                    [
                        {"cmd": "key_tap", "key": "SPACE", "mods": ["CMD"]},
                        {"cmd": "key_text", "text": "ClipPull", "timeout": 25.0},
                        {"cmd": "key_tap", "key": "ENTER"},
                        {"cmd": "key_tap", "key": "ENTER"},
                    ],
                )
                # Ensure no Cmd+V and slot 1 is preserved
                self.assertFalse(
                    any(c.get("key") == "V" and "CMD" in (c.get("mods") or []) for c in hid_calls)
                )
                _, slot1_after = self._req(base + "/api/slots/1/raw")
                self.assertEqual(slot1_after.decode("utf-8"), "测试主动中文推送\n第二行")

                # 2. Push existing slot 3 (no content) -> updates active_push_slot=3, preserves slot 3
                hid_calls.clear()
                st_push3, raw_push3 = self._req(
                    base + "/api/clipboard/push",
                    method="POST",
                    body={
                        "slot": 3,
                        "spotlight_wait_sec": 0,
                        "search_wait_sec": 0,
                        "ime_commit_wait_sec": 0,
                    },
                )
                self.assertEqual(st_push3, 200)
                self.assertEqual(json.loads(raw_push3)["active_push_slot"], 3)
                _, act_raw3 = self._req(base + "/api/slots/active/raw")
                self.assertEqual(act_raw3.decode("utf-8"), "槽位3固定文本")

                # 3. Push empty slot 4 -> 400 slot_empty, 0 HID calls
                hid_calls.clear()
                st_empty, raw_empty = self._req(
                    base + "/api/clipboard/push",
                    method="POST",
                    body={"slot": 4},
                )
                self.assertEqual(st_empty, 400)
                self.assertEqual(json.loads(raw_empty)["error"], "slot_empty")
                self.assertEqual(hid_calls, [])

                # 4. trigger_hid=False -> updates slot & pointer with 0 HID calls
                hid_calls.clear()
                st_nohid, raw_nohid = self._req(
                    base + "/api/clipboard/push",
                    method="POST",
                    body={"slot": 5, "content": "静默更新槽位5", "trigger_hid": False},
                )
                self.assertEqual(st_nohid, 200)
                d_nohid = json.loads(raw_nohid)
                self.assertTrue(d_nohid["ok"])
                self.assertFalse(d_nohid["triggered_hid"])
                self.assertEqual(d_nohid["active_push_slot"], 5)
                self.assertEqual(hid_calls, [])
            finally:
                srv.shutdown()
                srv.server_close()

    def test_monitor_anchor_url_reporting_and_sync_endpoint(self) -> None:
        # 1. URL resolution priority: explicit > env > bind_host > detect_lan_ipv4
        self.assertEqual(
            resolve_monitor_advertise_url(
                8765, bind_host="0.0.0.0", explicit_url="http://10.0.0.5:8765/"
            ),
            "http://10.0.0.5:8765",
        )
        with mock.patch.dict(
            os.environ, {"XIAO_MONITOR_PUBLIC_URL": "http://172.16.1.9:9000/"}
        ):
            self.assertEqual(
                resolve_monitor_advertise_url(8765, bind_host="0.0.0.0"),
                "http://172.16.1.9:9000",
            )
        with mock.patch.dict(os.environ, {"XIAO_MONITOR_PUBLIC_URL": ""}):
            self.assertEqual(
                resolve_monitor_advertise_url(8765, bind_host="192.168.50.10"),
                "http://192.168.50.10:8765",
            )
            with mock.patch("vision.monitor_server.detect_lan_ipv4", return_value="192.168.1.88"):
                self.assertEqual(
                    resolve_monitor_advertise_url(8765, bind_host="0.0.0.0"),
                    "http://192.168.1.88:8765",
                )

        # 2. report_monitor_url_to_device probes get_monitor_url for peer IP hint & calls set_monitor_url
        dev_calls: list[dict] = []

        def fake_dev(payload: dict) -> dict:
            dev_calls.append(payload)
            if payload.get("cmd") == "get_monitor_url":
                return {
                    "ok": True,
                    "wifi_connected": True,
                    "wifi_ip": "192.168.31.77",
                    "ap_active": False,
                    "ap_ip": "",
                }
            if payload.get("cmd") == "set_monitor_url":
                return {"ok": True, "monitor_url": payload.get("url"), "persisted": True}
            return {"ok": False}

        with (
            mock.patch.dict(os.environ, {"XIAO_MONITOR_PUBLIC_URL": ""}),
            mock.patch("vision.monitor_server.detect_lan_ipv4", return_value="192.168.31.12") as m_det,
        ):
            rep = report_monitor_url_to_device(
                port=8765,
                bind_host="0.0.0.0",
                device_fn=fake_dev,
            )
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["url"], "http://192.168.31.12:8765")
        self.assertEqual(rep["peer_ip"], "192.168.31.77")
        m_det.assert_called_once_with(preferred_peer_ip="192.168.31.77")
        self.assertEqual([c["cmd"] for c in dev_calls], ["get_monitor_url", "set_monitor_url"])

        # 3. auto_report_anchor + POST /api/monitor_url/sync + /api/health
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            synced_evt = threading.Event()
            anchor_calls: list[dict] = []

            def fake_anchor_dev(payload: dict) -> dict:
                anchor_calls.append(payload)
                if payload.get("cmd") == "set_monitor_url":
                    synced_evt.set()
                    return {"ok": True, "monitor_url": payload.get("url"), "persisted": True}
                return {"ok": True, "wifi_ip": "192.168.31.77", "ap_active": False}

            srv = start_monitor_thread(
                host="127.0.0.1",
                port=0,
                live_dir=tmp_path / "live",
                log_dir=tmp_path / "logs",
                settings_path=tmp_path / "logs" / "platform_settings.json",
                clipboard_path=tmp_path / "logs" / "clipboard_slots.json",
                advertise_url="http://192.168.31.12:8765",
                auto_report_anchor=True,
                anchor_device_fn=fake_anchor_dev,
            )
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            try:
                self.assertTrue(synced_evt.wait(timeout=3.0))
                st_h, raw_h = self._req(base + "/api/health")
                self.assertEqual(st_h, 200)
                health_data = json.loads(raw_h)
                self.assertEqual(
                    health_data["monitor"]["anchor_sync"]["url"],
                    "http://192.168.31.12:8765",
                )

                # Localhost POST /api/monitor_url/sync with override URL
                st_sync, raw_sync = self._req(
                    base + "/api/monitor_url/sync",
                    method="POST",
                    body={"url": "http://192.168.144.2:8765", "persist": False},
                )
                self.assertEqual(st_sync, 200)
                sync_res = json.loads(raw_sync)
                self.assertTrue(sync_res["ok"])
                self.assertEqual(sync_res["url"], "http://192.168.144.2:8765")
                self.assertFalse(anchor_calls[-1]["persist"])

                # Non-loopback POST /api/monitor_url/sync -> 403 localhost_only
                with mock.patch("vision.monitor_server.is_loopback_address", return_value=False):
                    st_lan, raw_lan = self._req(
                        base + "/api/monitor_url/sync",
                        method="POST",
                        body={"url": "http://1.2.3.4:8765"},
                    )
                    self.assertEqual(st_lan, 403)
                    self.assertEqual(json.loads(raw_lan)["error"], "localhost_only")
            finally:
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
