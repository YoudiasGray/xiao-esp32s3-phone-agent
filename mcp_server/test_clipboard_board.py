"""Unit and HTTP tests for Shared Text Clipboard Board (/clipboard & /api/slots)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from mcp_server.clipboard_store import (  # noqa: E402
    MAX_CLIPBOARD_SLOTS,
    MAX_CLIPBOARD_TEXT_LEN,
    ClipboardStore,
)
from vision.monitor_server import start_monitor_thread  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
