"""Unit and end-to-end MCP stdio tests for mcp_server."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
from urllib.error import HTTPError
from urllib.request import urlopen

from PIL import Image as PilImage
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from mcp_server import server as mcp_server_mod  # noqa: E402
from mcp_server.audit_logger import AuditLogger  # noqa: E402
from mcp_server.playbook_store import PlaybookStore  # noqa: E402
from vision.monitor_server import start_monitor_thread  # noqa: E402


EXPECTED_TOOLS = {
    "device_status",
    "switch_ble_slot",
    "capture_screen",
    "scroll_capture_series",
    "phone_tap",
    "phone_long_press",
    "phone_swipe",
    "phone_scroll",
    "phone_goto",
    "phone_type_text",
    "phone_key_tap",
    "phone_batch",
    "phone_spotlight_run",
    "phone_check_connection",
    "phone_keep_awake",
    "phone_clipboard_set",
    "phone_clipboard_get",
    "phone_clipboard_push",
    "platform_settings_get",
    "platform_settings_update",
    "human_yield_configure",
    "human_yield_status",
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

    def test_playbook_plugin_dirs_mounting_and_readonly_safety(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            local_dir = root / "local"
            plugin_a = root / "plugin_a"
            plugin_b = root / "plugin_b"
            plugin_a.mkdir()
            plugin_b.mkdir()

            yaml_path = plugin_a / "wechat_export.yaml"
            yaml_path.write_text(
                "\n".join(
                    [
                        "id: plugin-wechat-contacts",
                        "title: 导出微信联系人列表",
                        "platform: ios",
                        "execution_mode: hid_ui_steps",
                        "summary: 使用 scroll_capture_series 抓取通讯录长列表",
                        "triggers:",
                        "  - 导出微信通讯录",
                        "  - 微信联系人清单",
                        "steps:",
                        "  - action: scroll_capture_series",
                        "    args: {max_pages: 10}",
                    ]
                ),
                encoding="utf-8",
            )
            json_path = plugin_b / "crm_sync.json"
            json_payload = {
                "id": "plugin-crm-sync",
                "title": "CRM 客户同步",
                "platform": "android",
                "execution_mode": "hybrid",
                "summary": "打开 CRM 并同步客户",
                "triggers": ["同步CRM客户", "crm sync"],
                "steps": [{"action": "android_launch_app", "args": {"package": "com.example.crm"}}],
            }
            json_path.write_text(json.dumps(json_payload, ensure_ascii=False), encoding="utf-8")

            env_val = f"{plugin_a}{os.pathsep}{plugin_b}"
            orig_env = os.environ.get("XIAO_PLAYBOOK_DIRS")
            os.environ["XIAO_PLAYBOOK_DIRS"] = env_val
            try:
                store = PlaybookStore(local_dir=local_dir)
                plugins = store.list_playbooks(scope="plugin")
                plugin_ids = {pb["id"] for pb in plugins}
                self.assertEqual(plugin_ids, {"plugin-wechat-contacts", "plugin-crm-sync"})
                self.assertTrue(all(pb["scope"] == "plugin" for pb in plugins))

                # Searching finds mounted plugin playbooks seamlessly.
                hit = store.search_playbooks("帮我导出微信通讯录", platform="ios")
                self.assertTrue(hit["matched"])
                self.assertEqual(hit["results"][0]["id"], "plugin-wechat-contacts")
                self.assertEqual(hit["results"][0]["scope"], "plugin")

                hit_json = store.search_playbooks("crm sync", platform="android")
                self.assertTrue(hit_json["matched"])
                self.assertEqual(hit_json["results"][0]["id"], "plugin-crm-sync")

                # Deleting plugin playbook is blocked and external file stays intact.
                del_res = store.delete_playbook("plugin-wechat-contacts")
                self.assertFalse(del_res["ok"])
                self.assertEqual(del_res["error"], "cannot_delete_plugin")
                self.assertTrue(yaml_path.is_file())

                # Recording outcome updates in-memory overlay without mutating external file or local_dir.
                before_yaml = yaml_path.read_text(encoding="utf-8")
                out_res = store.record_outcome(
                    "plugin-wechat-contacts",
                    success=True,
                    note="plugin run ok",
                    new_pitfall="需提前进入通讯录 Tab",
                )
                self.assertTrue(out_res["ok"])
                self.assertTrue(out_res["read_only_plugin"])
                self.assertFalse(out_res["persisted"])
                self.assertEqual(out_res["playbook"]["scope"], "plugin")
                self.assertEqual(out_res["playbook"]["success_count"], 1)
                self.assertEqual(yaml_path.read_text(encoding="utf-8"), before_yaml)
                self.assertFalse((local_dir / "plugin-wechat-contacts.yaml").exists())

                fetched = store.get_playbook("plugin-wechat-contacts")
                self.assertIsNotNone(fetched)
                self.assertEqual(fetched["success_count"], 1)
                self.assertIn("需提前进入通讯录 Tab", fetched["pitfalls"])
            finally:
                if orig_env is None:
                    os.environ.pop("XIAO_PLAYBOOK_DIRS", None)
                else:
                    os.environ["XIAO_PLAYBOOK_DIRS"] = orig_env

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
            with (
                tempfile.TemporaryDirectory() as tmpdir,
                tempfile.TemporaryDirectory() as logdir,
                tempfile.TemporaryDirectory() as plugdir,
            ):
                (Path(plugdir) / "sample_plugin.yaml").write_text(
                    "\n".join(
                        [
                            "id: stdio-plugin-demo",
                            "title: 插件演示导出",
                            "platform: ios",
                            "triggers:",
                            "  - 插件演示导出",
                            "steps:",
                            "  - action: scroll_capture_series",
                        ]
                    ),
                    encoding="utf-8",
                )
                env = os.environ.copy()
                env["XIAO_PLAYBOOKS_LOCAL_DIR"] = tmpdir
                env["XIAO_PLAYBOOK_DIRS"] = plugdir
                env["XIAO_AUDIT_LOG_DIR"] = logdir
                env["XIAO_SETTINGS_PATH"] = str(Path(logdir) / "platform_settings.json")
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

                        # 1. Search built-in & mounted plugin playbooks
                        sr = await session.call_tool(
                            "playbook_search",
                            {"query": "获取当前已安装app清单", "platform": "android"},
                        )
                        sr_data = json.loads(sr.content[0].text)
                        self.assertTrue(sr_data["matched"])
                        self.assertEqual(sr_data["results"][0]["id"], "list-installed-apps-android")

                        pl_plugin = await session.call_tool(
                            "playbook_list", {"platform": "ios", "scope": "plugin"}
                        )
                        pl_plugin_data = json.loads(pl_plugin.content[0].text)
                        self.assertTrue(pl_plugin_data["ok"])
                        self.assertEqual(pl_plugin_data["count"], 1)
                        self.assertEqual(
                            pl_plugin_data["playbooks"][0]["id"], "stdio-plugin-demo"
                        )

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

                        # 6. Platform settings & keep_awake tools
                        sg = await session.call_tool("platform_settings_get", {})
                        sg_data = json.loads(sg.content[0].text)
                        self.assertTrue(sg_data["ok"])
                        self.assertTrue(sg_data["settings"]["keep_awake"]["enabled"])
                        self.assertEqual(sg_data["settings"]["keep_awake"]["interval_sec"], 8)
                        self.assertEqual(sg_data["settings"]["keep_awake"]["ttl_sec"], 0)

                        su = await session.call_tool(
                            "platform_settings_update",
                            {
                                "patch": {
                                    "keep_awake": {"interval_sec": 2, "ttl_sec": 120},
                                    "hid": {"swipe_hold_end_ms": 200},
                                }
                            },
                        )
                        su_data = json.loads(su.content[0].text)
                        self.assertTrue(su_data["ok"])
                        self.assertEqual(su_data["settings"]["keep_awake"]["interval_sec"], 5)
                        self.assertEqual(su_data["settings"]["hid"]["swipe_hold_end_ms"], 200)

                        ka = await session.call_tool(
                            "phone_keep_awake",
                            {"enabled": True, "interval_sec": 30},
                        )
                        ka_data = json.loads(ka.content[0].text)
                        self.assertIsInstance(ka_data, dict)
                        self.assertIn("ok", ka_data)

                        sg2 = await session.call_tool("platform_settings_get", {})
                        sg2_data = json.loads(sg2.content[0].text)
                        self.assertTrue(sg2_data["settings"]["keep_awake"]["enabled"])
                        self.assertEqual(sg2_data["settings"]["keep_awake"]["interval_sec"], 30)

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

    def test_phone_spotlight_run_sequence_and_ime_commit(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmpdir:
                log_dir = Path(tmpdir) / "logs"
                sample_png = Path(tmpdir) / "verified.png"
                PilImage.new("RGB", (120, 200), (40, 120, 200)).save(sample_png)

                calls: list[tuple[str, dict]] = []

                async def _fake_arequest(cmd: str, **kwargs):
                    calls.append((cmd, kwargs))
                    return {"ok": True, "cmd": cmd}

                async def _noop_sleep(_sec: float) -> None:
                    return None

                with (
                    mock.patch.object(mcp_server_mod, "audit", AuditLogger(log_dir=log_dir)),
                    mock.patch.object(mcp_server_mod.transport, "arequest", side_effect=_fake_arequest),
                    mock.patch.object(mcp_server_mod.asyncio, "sleep", side_effect=_noop_sleep),
                ):
                    # 1. Default ime_commit=True -> Cmd+Space, key_text, double ENTER
                    res_double = await mcp_server_mod.phone_spotlight_run("Settings")
                    self.assertTrue(res_double["ok"])
                    self.assertEqual(res_double["enter_count"], 2)
                    self.assertEqual(
                        calls,
                        [
                            ("key_tap", {"key": "SPACE", "mods": ["CMD"]}),
                            ("key_text", {"text": "Settings", "timeout": 25.0}),
                            ("key_tap", {"key": "ENTER"}),
                            ("key_tap", {"key": "ENTER"}),
                        ],
                    )

                    # 2. ime_commit=False -> single ENTER
                    calls.clear()
                    res_single = await mcp_server_mod.phone_spotlight_run(
                        "MyShortcut", ime_commit=False
                    )
                    self.assertTrue(res_single["ok"])
                    self.assertEqual(res_single["enter_count"], 1)
                    self.assertEqual(
                        calls,
                        [
                            ("key_tap", {"key": "SPACE", "mods": ["CMD"]}),
                            ("key_text", {"text": "MyShortcut", "timeout": 25.0}),
                            ("key_tap", {"key": "ENTER"}),
                        ],
                    )

                    # 3. Empty query guard -> no transport call
                    calls.clear()
                    res_empty = await mcp_server_mod.phone_spotlight_run("   ")
                    self.assertFalse(res_empty["ok"])
                    self.assertEqual(res_empty["error"], "query_required")
                    self.assertEqual(calls, [])

                    # 4. verify_capture=True -> returns [json_payload, Image]
                    calls.clear()
                    with mock.patch.object(
                        mcp_server_mod,
                        "_capture_frame_for_source",
                        return_value=({"ok": True, "source": "live_frame"}, str(sample_png)),
                    ):
                        res_cap = await mcp_server_mod.phone_spotlight_run(
                            "Calendar", ime_commit=True, verify_capture=True
                        )
                    self.assertIsInstance(res_cap, list)
                    self.assertEqual(len(res_cap), 2)
                    meta = json.loads(res_cap[0])
                    self.assertTrue(meta["ok"])
                    self.assertEqual(meta["enter_count"], 2)
                    self.assertTrue(meta["capture"]["ok"])

        asyncio.run(_run())

    def test_phone_clipboard_push_active_slot_and_no_auto_clear(self) -> None:
        from mcp_server.clipboard_store import ClipboardStore

        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmpdir:
                tmp_path = Path(tmpdir)
                log_dir = tmp_path / "logs"
                clip_store = ClipboardStore(clipboard_path=log_dir / "clipboard_slots.json")
                calls: list[tuple[str, dict]] = []

                async def _fake_arequest(cmd: str, **kwargs):
                    calls.append((cmd, kwargs))
                    return {"ok": True, "cmd": cmd}

                async def _noop_sleep(_sec: float) -> None:
                    return None

                with (
                    mock.patch.object(mcp_server_mod, "audit", AuditLogger(log_dir=log_dir)),
                    mock.patch.object(mcp_server_mod, "clipboard_store", clip_store),
                    mock.patch.object(mcp_server_mod.transport, "arequest", side_effect=_fake_arequest),
                    mock.patch.object(mcp_server_mod.asyncio, "sleep", side_effect=_noop_sleep),
                ):
                    # 1. Push Chinese text to default slot 1 -> writes slot 1, sets active=1, triggers ClipPull, no Cmd+V, no clear
                    res1 = await mcp_server_mod.phone_clipboard_push(
                        content="大段中文主动推送测试",
                    )
                    self.assertTrue(res1["ok"])
                    self.assertEqual(res1["slot"], 1)
                    self.assertEqual(res1["active_push_slot"], 1)
                    self.assertEqual(
                        calls,
                        [
                            ("key_tap", {"key": "SPACE", "mods": ["CMD"]}),
                            ("key_text", {"text": "ClipPull", "timeout": 25.0}),
                            ("key_tap", {"key": "ENTER"}),
                            ("key_tap", {"key": "ENTER"}),
                        ],
                    )
                    self.assertEqual(clip_store.get_slot(1)["content"], "大段中文主动推送测试")

                    # 2. Push pre-existing slot 3 -> switches active=3, preserves slot 3
                    await mcp_server_mod.phone_clipboard_set("槽位3复用内容", slot=3)
                    calls.clear()
                    res3 = await mcp_server_mod.phone_clipboard_push(content=None, slot=3)
                    self.assertTrue(res3["ok"])
                    self.assertEqual(res3["slot"], 3)
                    self.assertEqual(res3["active_push_slot"], 3)
                    self.assertEqual(clip_store.get_slot(3)["content"], "槽位3复用内容")
                    self.assertEqual(len(calls), 4)

                    # 3. Empty slot 4 -> returns slot_empty without calling transport
                    calls.clear()
                    res_empty = await mcp_server_mod.phone_clipboard_push(content=None, slot=4)
                    self.assertFalse(res_empty["ok"])
                    self.assertEqual(res_empty["error"], "slot_empty")
                    self.assertEqual(calls, [])

                    # 4. phone_clipboard_get(0) returns active_push_slot
                    res_all = await mcp_server_mod.phone_clipboard_get(0)
                    self.assertTrue(res_all["ok"])
                    self.assertEqual(res_all["active_push_slot"], 3)

        asyncio.run(_run())

    def test_phone_scroll_tool_precise_and_fast_modes(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmpdir:
                log_dir = Path(tmpdir)
                calls: list[tuple[str, dict]] = []

                def _fake_request(cmd: str, **kwargs):
                    calls.append((cmd, kwargs))
                    return {"ok": True, "cmd": cmd, **kwargs}

                with (
                    mock.patch.object(mcp_server_mod, "audit", AuditLogger(log_dir=log_dir)),
                    mock.patch.object(mcp_server_mod.transport, "request", side_effect=_fake_request),
                ):
                    res_p = await mcp_server_mod.phone_scroll(mode="precise", dy=0.22)
                    self.assertTrue(res_p["ok"])
                    self.assertEqual(res_p["mode"], "precise")
                    self.assertEqual(res_p["stroke_count"], 1)
                    self.assertEqual(calls[-1][0], "swipe")
                    self.assertEqual(calls[-1][1]["profile"], "ease_out")
                    self.assertEqual(calls[-1][1]["brake_ms"], 140)

                    calls.clear()
                    res_f = await mcp_server_mod.phone_scroll(
                        mode="fast",
                        direction="up",
                        intensity="hard",
                        count=2,
                        settle_sec=0.0,
                    )
                    self.assertTrue(res_f["ok"])
                    self.assertEqual(res_f["mode"], "fast")
                    self.assertEqual(res_f["count"], 2)
                    self.assertEqual(len(calls), 2)
                    self.assertEqual(calls[0][1]["profile"], "fling")
                    self.assertEqual(calls[0][1]["brake_ms"], 0)
                    self.assertLess(calls[0][1]["y1"], calls[0][1]["y2"])

                    res_bad = await mcp_server_mod.phone_scroll(mode="invalid")
                    self.assertFalse(res_bad["ok"])

        asyncio.run(_run())

    def test_keep_awake_persist_default_and_session_guard(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmpdir:
                root = Path(tmpdir)
                store = mcp_server_mod.PlatformSettingsStore(
                    settings_path=root / "platform_settings.json"
                )
                audit = AuditLogger(log_dir=root / "logs")
                calls: list[tuple[str, dict]] = []

                async def _fake_arequest(cmd: str, timeout: float = 5.0, **kwargs):
                    del timeout
                    calls.append((cmd, kwargs))
                    return {
                        "ok": True,
                        "cmd": cmd,
                        "persisted": bool(kwargs.get("persist", False)),
                        "keep_awake_enabled": bool(kwargs.get("enabled", False)),
                        "keep_awake_interval_sec": int(kwargs.get("interval_sec", 18)),
                        "keep_awake_ttl_sec": int(kwargs.get("ttl_sec", 0)),
                        "keep_awake_jitter": int(kwargs.get("jitter", 48)),
                    }

                with (
                    mock.patch.object(mcp_server_mod, "settings_store", store),
                    mock.patch.object(mcp_server_mod, "audit", audit),
                    mock.patch.object(
                        mcp_server_mod.transport, "arequest", side_effect=_fake_arequest
                    ),
                ):
                    # 1. Default ttl_sec == 0 & phone_keep_awake defaults persist=True
                    self.assertEqual(store.get()["keep_awake"]["ttl_sec"], 0)
                    res = await mcp_server_mod.phone_keep_awake(
                        enabled=True, interval_sec=20
                    )
                    self.assertTrue(res["ok"])
                    self.assertTrue(res["persisted"])
                    self.assertEqual(calls[-1][0], "keep_awake")
                    self.assertTrue(calls[-1][1]["persist"])
                    self.assertEqual(calls[-1][1]["ttl_sec"], 0)
                    self.assertTrue(store.get()["keep_awake"]["enabled"])

                    # 2. Persistent keep_awake ON -> session_start/finish must NOT turn it off
                    calls.clear()
                    st = await mcp_server_mod.session_start(
                        request="测试持续保活不被会话结束关闭",
                        platform="ios",
                        analysis="test",
                        plan="test",
                    )
                    self.assertTrue(st["ok"])
                    fn = await mcp_server_mod.session_finish(
                        status="completed",
                        actual_outcome="ok",
                        lessons="ok",
                    )
                    self.assertTrue(fn["ok"])
                    self.assertEqual(calls, [])

                    # 3. Persistent keep_awake OFF & auto_on_session=True -> temporary persist=False
                    store.update({"keep_awake": {"enabled": False, "auto_on_session": True}})
                    calls.clear()
                    await mcp_server_mod.session_start(
                        request="测试临时会话保活",
                        platform="ios",
                        analysis="test",
                        plan="test",
                    )
                    await mcp_server_mod.session_finish(
                        status="completed",
                        actual_outcome="ok",
                        lessons="ok",
                    )
                    self.assertEqual(len(calls), 2)
                    self.assertTrue(calls[0][1]["enabled"])
                    self.assertFalse(calls[0][1]["persist"])
                    self.assertFalse(calls[1][1]["enabled"])
                    self.assertFalse(calls[1][1]["persist"])

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
