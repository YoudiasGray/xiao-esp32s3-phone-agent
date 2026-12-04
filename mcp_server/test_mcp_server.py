"""Unit and end-to-end MCP stdio tests for mcp_server."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from mcp_server.playbook_store import PlaybookStore  # noqa: E402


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
            with tempfile.TemporaryDirectory() as tmpdir:
                env = os.environ.copy()
                env["XIAO_PLAYBOOKS_LOCAL_DIR"] = tmpdir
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

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
