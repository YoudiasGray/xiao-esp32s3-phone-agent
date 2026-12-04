"""Unit and end-to-end MCP stdio tests for mcp_server."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from urllib.error import HTTPError
from urllib.request import urlopen

from PIL import Image as PilImage
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from mcp_server.audit_logger import AuditLogger  # noqa: E402
from mcp_server.playbook_store import PlaybookStore  # noqa: E402
from vision.monitor_server import start_monitor_thread  # noqa: E402


EXPECTED_TOOLS = {
    "device_status",
    "switch_ble_slot",
    "capture_screen",
    "phone_tap",
    "phone_long_press",
    "phone_swipe",
    "phone_goto",
    "phone_type_text",
    "phone_key_tap",
    "phone_batch",
    "android_list_apps",
    "android_launch_app",
    "android_foreground_app",
    "playbook_search",
    "playbook_list",
    "playbook_get",
    "playbook_learn",
    "playbook_record_outcome",
    "playbook_delete",
    "session_start",
    "session_finish",
    "session_history",
}


class PlaybookAndMcpTests(unittest.TestCase):
    def test_playbook_search_builtin_chinese(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store = PlaybookStore(local_dir=Path(tmpdir))

            res_android = store.search_playbooks("帮我获取当前已安装app清单", platform="android")
            self.assertTrue(res_android["matched"])
            self.assertEqual(res_android["match_level"], "strong")
            self.assertEqual(res_android["results"][0]["id"], "list-installed-apps-android")

            res_ios = store.search_playbooks("帮我获取当前已安装app清单", platform="ios")
            self.assertTrue(res_ios["matched"])
            self.assertEqual(res_ios["match_level"], "strong")
            self.assertEqual(res_ios["results"][0]["id"], "list-installed-apps-ios")

    def test_playbook_search_unknown_triggers_guidance(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store = PlaybookStore(local_dir=Path(tmpdir))
            res = store.search_playbooks("帮我打开火星银行转账", platform="any")
            self.assertFalse(res["matched"])
            self.assertEqual(res["match_level"], "none")
            self.assertEqual(res["results"], [])
            self.assertTrue(res.get("guidance_hint"))

    def test_playbook_learn_outcome_and_delete_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store = PlaybookStore(local_dir=Path(tmpdir))

            learned = store.learn_playbook(
                title="公司考勤一键打卡",
                platform="ios",
                triggers=["公司打卡", "上班考勤打卡"],
                steps=[
                    {"action": "phone_key_tap", "args": {"key": "SPACE", "mods": ["CMD"]}},
                    {"action": "phone_type_text", "args": {"text": "WorkCheck"}},
                ],
                summary="打开内部考勤应用并签到",
                pitfalls=["需确认已连公司内网 Wi-Fi"],
            )
            self.assertTrue(learned["ok"])
            self.assertTrue(learned["created"])
            pb_id = learned["playbook"]["id"]

            hit = store.search_playbooks("帮我公司考勤打卡", platform="ios")
            self.assertTrue(hit["matched"])
            self.assertEqual(hit["results"][0]["id"], pb_id)

            store.record_outcome(pb_id, success=True, note="首次验证通过")
            r2 = store.record_outcome(pb_id, success=True, note="第二次通过")
            self.assertTrue(r2["ok"])
            self.assertEqual(r2["playbook"]["confidence"], "high")

            r3 = store.record_outcome(pb_id, success=False, new_pitfall="需先关闭弹窗")
            self.assertIn("需先关闭弹窗", r3["playbook"]["pitfalls"])

            del_local = store.delete_playbook(pb_id)
            self.assertTrue(del_local["ok"])

            del_builtin = store.delete_playbook("list-installed-apps-android")
            self.assertFalse(del_builtin["ok"])
            self.assertEqual(del_builtin["error"], "cannot_delete_builtin")

    def test_mcp_stdio_end_to_end(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmpdir, tempfile.TemporaryDirectory() as logdir:
                env = os.environ.copy()
                env["XIAO_PLAYBOOKS_LOCAL_DIR"] = tmpdir
                env["XIAO_AUDIT_LOG_DIR"] = logdir
                params = StdioServerParameters(
                    command=sys.executable,
                    args=["-m", "mcp_server.server"],
                    cwd=str(REPO_ROOT),
                    env=env,
                )
                async with stdio_client(params) as (read, write):
                    async with ClientSession(read, write) as session:
                        await session.initialize()

                        tools_resp = await session.list_tools()
                        tool_names = {t.name for t in tools_resp.tools}
                        self.assertEqual(tool_names, EXPECTED_TOOLS)

                        prompts_resp = await session.list_prompts()
                        prompt_names = {p.name for p in prompts_resp.prompts}
                        self.assertIn("phone_agent_workflow", prompt_names)

                        # 1. Search built-in playbook
                        sr = await session.call_tool(
                            "playbook_search",
                            {"query": "获取当前已安装app清单", "platform": "android"},
                        )
                        sr_data = json.loads(sr.content[0].text)
                        self.assertTrue(sr_data["matched"])
                        self.assertEqual(sr_data["results"][0]["id"], "list-installed-apps-android")

                        # 2. Learn + record outcome through live MCP tools
                        lr = await session.call_tool(
                            "playbook_learn",
                            {
                                "title": "每日导出备忘录",
                                "platform": "ios",
                                "triggers": ["导出备忘录清单"],
                                "steps": [{"action": "phone_key_tap", "args": {"key": "ENTER"}}],
                            },
                        )
                        lr_data = json.loads(lr.content[0].text)
                        self.assertTrue(lr_data["ok"])
                        new_id = lr_data["playbook"]["id"]

                        rr = await session.call_tool(
                            "playbook_record_outcome",
                            {"playbook_id": new_id, "success": True, "note": "MCP e2e ok"},
                        )
                        rr_data = json.loads(rr.content[0].text)
                        self.assertTrue(rr_data["ok"])
                        self.assertEqual(rr_data["playbook"]["success_count"], 1)

                        # 3. Call android_list_apps (graceful even when no Android device is attached)
                        ar = await session.call_tool("android_list_apps", {})
                        ar_data = json.loads(ar.content[0].text)
                        self.assertIsInstance(ar_data, dict)
                        self.assertIn("ok", ar_data)

                        # 4. Validate switch_ble_slot range guard & live device_status
                        sw_bad = await session.call_tool("switch_ble_slot", {"slot": 16})
                        sw_bad_data = json.loads(sw_bad.content[0].text)
                        self.assertFalse(sw_bad_data["ok"])

                        ds = await session.call_tool("device_status", {})
                        ds_data = json.loads(ds.content[0].text)
                        self.assertTrue(ds_data["ok"])
                        self.assertIn("hardware", ds_data)
                        self.assertIn("capture_targets", ds_data)
                        if ds_data["hardware"].get("ok"):
                            self.assertEqual(
                                ds_data["hardware"].get("hid_pointer_mode"), "absolute"
                            )
                            self.assertEqual(
                                ds_data["hardware"].get("ble_max_slots"), 15
                            )

                        # 5. Exercise session_start / session_finish / session_history audit trail
                        st = await session.call_tool(
                            "session_start",
                            {
                                "request": "测试自然语言请求",
                                "platform": "ios",
                                "analysis": "命中已沉淀方案",
                                "plan": "1. 检查状态 2. 结束记录",
                                "playbook_id": new_id,
                            },
                        )
                        st_data = json.loads(st.content[0].text)
                        self.assertTrue(st_data["ok"])
                        sid = st_data["session_id"]

                        fn = await session.call_tool(
                            "session_finish",
                            {
                                "status": "completed",
                                "actual_outcome": "MCP 端到端审计测试通过",
                                "lessons": "一切正常",
                            },
                        )
                        fn_data = json.loads(fn.content[0].text)
                        self.assertTrue(fn_data["ok"])
                        self.assertTrue(Path(fn_data["report_path"]).is_file())

                        sh = await session.call_tool("session_history", {"session_id": sid})
                        sh_data = json.loads(sh.content[0].text)
                        self.assertTrue(sh_data["ok"])
                        self.assertEqual(sh_data["session"]["session_id"], sid)

        asyncio.run(_run())

    def test_audit_logger_lifecycle_and_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            logger = AuditLogger(log_dir=root / "logs")
            sample_png = root / "sample.png"
            PilImage.new("RGB", (120, 200), (20, 140, 220)).save(sample_png)

            started = logger.start_session(
                request="打开微信并查看消息",
                platform="ios",
                analysis="使用 Spotlight 搜索 WeChat",
                plan="1. Cmd+Space 2. 输入 WeChat",
                playbook_id="open-app-ios-spotlight",
            )
            self.assertTrue(started["ok"])
            sid = started["session_id"]

            logger.log_action(
                action="capture_screen",
                args={"source": "live"},
                result={"ok": True, "source": "live_frame", "width": 120, "height": 200},
                elapsed_ms=15,
                frame_path=sample_png,
            )
            logger.log_action(
                action="phone_tap",
                args={"x": 0.5, "y": 0.3, "button": "left", "count": 1},
                result={"ok": True},
                elapsed_ms=42,
            )

            latest = logger.get_latest_action()
            self.assertEqual(latest["action"], "phone_tap")
            self.assertEqual(latest["overlay"]["type"], "tap")

            finished = logger.finish_session(
                status="completed",
                actual_outcome="成功打开微信",
                lessons="Spotlight 秒开稳定",
            )
            self.assertTrue(finished["ok"])
            report_path = Path(finished["report_path"])
            self.assertTrue(report_path.is_file())
            self.assertIn("打开微信并查看消息", report_path.read_text(encoding="utf-8"))

            sessions = logger.list_sessions()
            self.assertEqual(len(sessions), 1)
            self.assertEqual(sessions[0]["session_id"], sid)
            detail = logger.get_session(sid)
            self.assertIsNotNone(detail)
            self.assertEqual(detail["step_count"], 2)
            self.assertEqual(len(detail["frame_files"]), 1)

    def test_monitor_server_endpoints(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            live_dir = root / "live"
            log_dir = root / "logs"
            live_dir.mkdir(parents=True, exist_ok=True)
            live_jpg = live_dir / "frame_00001.jpg"
            PilImage.new("RGB", (200, 400), (10, 90, 180)).save(live_jpg, format="JPEG")

            logger = AuditLogger(log_dir=log_dir)
            started = logger.start_session(request="测试监控台", platform="ios")
            sid = started["session_id"]
            logger.log_action(
                action="phone_tap",
                args={"x": 0.5, "y": 0.5},
                result={"ok": True},
                elapsed_ms=12,
                frame_path=live_jpg,
            )

            srv = start_monitor_thread(
                host="127.0.0.1", port=0, live_dir=live_dir, log_dir=log_dir
            )
            try:
                base = f"http://127.0.0.1:{srv.server_address[1]}"
                with urlopen(f"{base}/", timeout=5) as r:
                    self.assertEqual(r.status, 200)
                    self.assertIn("XIAO Phone Agent", r.read().decode("utf-8"))

                with urlopen(f"{base}/api/live.jpg", timeout=5) as r:
                    self.assertEqual(r.status, 200)
                    self.assertTrue(r.read().startswith(b"\xff\xd8"))

                with urlopen(f"{base}/api/latest", timeout=5) as r:
                    latest = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(latest["live_frame"]["available"])
                    self.assertEqual(latest["latest_action"]["overlay"]["type"], "tap")

                with urlopen(f"{base}/api/sessions", timeout=5) as r:
                    slist = json.loads(r.read().decode("utf-8"))
                    self.assertEqual(len(slist["sessions"]), 1)

                with urlopen(f"{base}/api/sessions/{sid}", timeout=5) as r:
                    sdetail = json.loads(r.read().decode("utf-8"))
                    self.assertEqual(sdetail["session_id"], sid)

                with self.assertRaises(HTTPError) as ctx:
                    urlopen(f"{base}/api/sessions/../frames/x.jpg", timeout=5)
                self.assertIn(ctx.exception.code, (400, 404))
            finally:
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
