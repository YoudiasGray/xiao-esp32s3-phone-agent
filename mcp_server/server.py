"""Unified MCP Server exposing Track 1 (HID Hand), Track 2 (Screen Eye), and Playbook Memory."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
import sys
from typing import Any

try:
    from mcp.server.mcpserver import Image, MCPServer as FastMCP
except ImportError:  # Fallback for mcp 1.x
    from mcp.server.fastmcp import FastMCP, Image  # type: ignore[no-redef]

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from mcp_server import android_tools  # noqa: E402
from mcp_server.playbook_store import PlaybookStore  # noqa: E402
from mcp_server.transport import XiaoTransport  # noqa: E402
from vision.screen_capture import (  # noqa: E402
    capture_android,
    capture_live_frame,
    capture_window,
    list_targets,
)

# MCP stdio uses stdout strictly for JSON-RPC messages; keep logs on stderr.
logging.basicConfig(stream=sys.stderr, level=logging.WARNING)

SERVER_INSTRUCTIONS = """
你是连接到 Seeed Studio XIAO ESP32S3 Plus 物理手机控制硬件的 AI 手机自动化助手，同时拥有“手”（BLE 绝对坐标键鼠 HID + ADB）与“眼”（Android ADB 截屏 + iPhone/投屏窗口抓帧）。

面对用户的自然语言手机控制需求，请严格遵循以下闭环原则：
1. 【先查记忆与状态】：优先调用 `playbook_search(query, platform)` 检索已沉淀的操作方案，并调用 `device_status()` 确认当前激活槽位、BLE 连接、ADB 设备与投屏窗口状态。
2. 【明确决策：能做才做，不懂就问】：
   - 若命中高/中置信度 Playbook，或结合 `capture_screen` 与现有工具能明确推导出安全、完整的操作步骤 → 逐步执行，并在关键步骤后截屏验证。
   - 若**不知道如何做**（未命中 Playbook 且仅凭当前屏幕与工具无法确定安全、完整的操作入口/前置快捷指令/业务路径）→ **不要盲目乱点**！向用户简明说明已知状态与缺失信息，直接向用户提问确认具体操作方式。
3. 【边用边沉淀，越用越聪明】：
   - 当用户告诉你正确操作方法，或你通过探索成功完成一个新流程后，立即调用 `playbook_learn(...)` 将触发词、步骤与注意事项保存到本地知识库（`playbooks/local/`）。
   - 每次按 Playbook 执行完任务后，调用 `playbook_record_outcome(playbook_id, success, note, new_pitfall)` 记录成功/失败与新踩坑经验。
4. 【高危操作确认】：凡涉及支付、转账、删除/卸载、修改密码或发送重要外部消息，执行最后提交动作前必须先向用户确认。
5. 【坐标系约定】：屏幕与点击滑动统一采用归一化坐标 `0.0..1.0`（左上角 `(0.0, 0.0)`，右下角 `(1.0, 1.0)`）。
""".strip()

mcp = FastMCP("xiao-phone-agent", instructions=SERVER_INSTRUCTIONS)
transport = XiaoTransport()
store = PlaybookStore()


@mcp.prompt()
def phone_agent_workflow(goal: str, platform: str = "auto") -> str:
    """标准自然语言手机控制与自学习沉淀工作流提示词。"""
    return (
        f"目标需求：{goal}\n"
        f"目标平台：{platform}\n\n"
        "请按以下步骤处理：\n"
        "1. 调用 `playbook_search`（传入需求描述和平台）及 `device_status` 检查当前记忆与硬件状态。\n"
        "2. 如果命中 Playbook，或可通过 `capture_screen` 明确判断具体操作步骤，请立即执行并在关键步骤后截屏验证；"
        "完成后调用 `playbook_record_outcome` 更新成功次数或补充踩坑经验。\n"
        "3. 如果无法确定完整、安全的执行路径，不要盲目试错：清晰反馈已知状态与缺少的步骤，请用户告知操作方式；"
        "用户告知或本次验证成功后，调用 `playbook_learn` 将经验沉淀到本地 Playbook 库中。\n"
        "4. 涉及支付、删除、改密或对外发送重要信息前，务必先向用户确认。"
    )


@mcp.tool()
async def device_status() -> dict[str, Any]:
    """查询 XIAO ESP32S3 Plus 硬件/BLE 槽位状态，以及可用 Android ADB 与投屏窗口列表。"""
    hw_task = transport.arequest("config_get", timeout=8.0)
    targets_task = asyncio.to_thread(list_targets)
    hw_status, targets = await asyncio.gather(hw_task, targets_task)
    return {
        "ok": True,
        "transport_mode": transport.mode,
        "hardware": hw_status,
        "capture_targets": targets,
    }


@mcp.tool()
async def switch_ble_slot(slot: int) -> dict[str, Any]:
    """切换 XIAO 蓝牙 HID 槽位（1..15）；若槽位发生变化，开发板将重启约 3 秒。"""
    if slot < 1 or slot > 15:
        return {"ok": False, "error": "slot must be between 1 and 15"}
    return await transport.arequest("set_slot", slot=slot)


@mcp.tool()
async def capture_screen(
    source: str = "auto",
    target: str = "",
    auto_crop: bool = True,
    max_dim: int = 1280,
) -> Any:
    """抓取当前手机屏幕画面并自动裁掉黑边（source: auto|live|android|window），返回元信息与图像。"""
    src = (source or "auto").strip().lower()
    tgt = (target or "").strip()

    if src == "live":
        result = await asyncio.to_thread(
            capture_live_frame,
            live_dir=tgt or None,
            auto_crop=auto_crop,
            max_dim=max_dim,
        )
    elif src == "android":
        result = await asyncio.to_thread(
            capture_android, serial=tgt or None, max_dim=max_dim
        )
    elif src == "window":
        result = await asyncio.to_thread(
            capture_window,
            title_pattern=tgt or "UxPlay",
            auto_crop=auto_crop,
            max_dim=max_dim,
        )
    elif src == "auto":
        targets = await asyncio.to_thread(list_targets)
        android_online = [
            d
            for d in targets.get("android_devices", [])
            if d.get("state") == "device"
        ]
        windows = targets.get("mirror_windows", [])
        live_ready = bool(targets.get("live_frame", {}).get("available"))

        if tgt:
            matched_win = next(
                (w for w in windows if tgt.lower() in w["title"].lower()), None
            )
            matched_adb = next(
                (d for d in android_online if d["serial"] == tgt), None
            )
            if matched_win is not None:
                result = await asyncio.to_thread(
                    capture_window,
                    hwnd=matched_win["hwnd"],
                    title_pattern=matched_win["title"],
                    auto_crop=auto_crop,
                    max_dim=max_dim,
                )
            elif matched_adb is not None:
                result = await asyncio.to_thread(
                    capture_android, serial=matched_adb["serial"], max_dim=max_dim
                )
            else:
                result = await asyncio.to_thread(
                    capture_window,
                    title_pattern=tgt,
                    auto_crop=auto_crop,
                    max_dim=max_dim,
                )
        else:
            hw = await transport.arequest("config_get", timeout=4.0)
            active_slot_name = ""
            if isinstance(hw, dict) and hw.get("ok"):
                for item in hw.get("slots", []):
                    if item.get("active"):
                        active_slot_name = str(item.get("name", ""))
                        break
            prefer_android = "android" in active_slot_name.lower()

            if android_online and prefer_android:
                result = await asyncio.to_thread(
                    capture_android, serial=android_online[0]["serial"], max_dim=max_dim
                )
            elif live_ready:
                result = await asyncio.to_thread(
                    capture_live_frame,
                    auto_crop=auto_crop,
                    max_dim=max_dim,
                )
            elif android_online and not windows:
                result = await asyncio.to_thread(
                    capture_android, serial=android_online[0]["serial"], max_dim=max_dim
                )
            elif windows:
                result = await asyncio.to_thread(
                    capture_window,
                    hwnd=windows[0]["hwnd"],
                    title_pattern=windows[0]["title"],
                    auto_crop=auto_crop,
                    max_dim=max_dim,
                )
            else:
                return json.dumps(
                    {
                        "ok": False,
                        "error": "no_capture_target_found",
                        "capture_targets": targets,
                        "hint": "未检测到实时后台投屏帧（python -m vision.headless_airplay）、在线 ADB 设备或投屏窗口。详见 docs/screen_capture_setup.md。",
                    },
                    ensure_ascii=False,
                )
    else:
        return json.dumps(
            {"ok": False, "error": f"invalid_source: {source} (expected auto|live|android|window)"},
            ensure_ascii=False,
        )

    payload = json.dumps(result.to_dict(), ensure_ascii=False)
    if result.ok and result.path and Path(result.path).is_file():
        return [payload, Image(path=result.path)]
    return payload


@mcp.tool()
async def phone_tap(
    x: float, y: float, button: str = "left", count: int = 1
) -> dict[str, Any]:
    """在手机屏幕归一化坐标 (x, y) ∈ [0.0, 1.0] 执行物理蓝牙点击（兼容 iOS 辅助触控）。"""
    return await transport.arequest("tap", x=x, y=y, button=button, count=count)


@mcp.tool()
async def phone_long_press(
    x: float, y: float, ms: int = 700, button: str = "left"
) -> dict[str, Any]:
    """在归一化坐标 (x, y) 执行长按（默认 700ms）。"""
    return await transport.arequest("long_press", x=x, y=y, ms=ms, button=button)


@mcp.tool()
async def phone_swipe(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    duration_ms: int = 350,
    button: str = "left",
) -> dict[str, Any]:
    """从归一化坐标 (x1, y1) 平滑滑动到 (x2, y2)。"""
    return await transport.arequest(
        "swipe", x1=x1, y1=y1, x2=x2, y2=y2, duration_ms=duration_ms, button=button
    )


@mcp.tool()
async def phone_goto(x: float, y: float) -> dict[str, Any]:
    """将绝对坐标鼠标指针移动到 (x, y) ∈ [0.0, 1.0]（不点击）。"""
    return await transport.arequest("mouse_goto", x=x, y=y)


@mcp.tool()
async def phone_type_text(text: str) -> dict[str, Any]:
    """通过蓝牙 HID 键盘输入英文、数字与常用 ASCII 符号文本。"""
    return await transport.arequest("key_text", text=text, timeout=25.0)


@mcp.tool()
async def phone_key_tap(
    key: str, mods: list[str] | None = None
) -> dict[str, Any]:
    """发送单键或组合快捷键，例如 key='SPACE', mods=['CMD'] 或 key='ENTER'。"""
    return await transport.arequest("key_tap", key=key, mods=mods or [])


@mcp.tool()
async def phone_batch(steps: list[dict[str, Any]]) -> dict[str, Any]:
    """按顺序批量执行多个 HID 动作与 wait 步骤，减少往返延迟。"""
    return await transport.arequest("hid_batch", steps=steps, timeout=30.0)


@mcp.tool()
async def android_list_apps(
    third_party_only: bool = True, keyword: str = "", serial: str = ""
) -> dict[str, Any]:
    """通过 ADB 获取 Android 手机已安装应用包名清单（支持第三方过滤与关键字匹配）。"""
    return await asyncio.to_thread(
        android_tools.list_installed_apps,
        serial=serial,
        third_party_only=third_party_only,
        keyword=keyword,
    )


@mcp.tool()
async def android_launch_app(package: str, serial: str = "") -> dict[str, Any]:
    """通过 ADB 直接启动指定包名的 Android 应用。"""
    return await asyncio.to_thread(
        android_tools.launch_app, package=package, serial=serial
    )


@mcp.tool()
async def android_foreground_app(serial: str = "") -> dict[str, Any]:
    """通过 ADB 获取当前 Android 前台包名与 Activity。"""
    return await asyncio.to_thread(android_tools.get_foreground_app, serial=serial)


@mcp.tool()
async def playbook_search(
    query: str, platform: str = "any", limit: int = 5
) -> dict[str, Any]:
    """检索与自然语言需求匹配的内置及本地沉淀 Playbook；未命中时返回反馈询问指引。"""
    return await asyncio.to_thread(
        store.search_playbooks, query=query, platform=platform, limit=limit
    )


@mcp.tool()
async def playbook_list(
    platform: str = "any", scope: str = "all"
) -> dict[str, Any]:
    """列出内置与本地已沉淀的 Playbook 方案（scope: all|builtin|local）。"""
    items = await asyncio.to_thread(
        store.list_playbooks, platform=platform, scope=scope
    )
    return {"ok": True, "count": len(items), "playbooks": items}


@mcp.tool()
async def playbook_get(playbook_id: str) -> dict[str, Any]:
    """按 ID 读取某条 Playbook 的完整步骤、触发词与踩坑记录。"""
    pb = await asyncio.to_thread(store.get_playbook, playbook_id)
    if not pb:
        return {"ok": False, "error": f"playbook_not_found: {playbook_id}"}
    return {"ok": True, "playbook": pb}


@mcp.tool()
async def playbook_learn(
    title: str,
    platform: str,
    steps: list[dict[str, Any]],
    triggers: list[str],
    summary: str = "",
    playbook_id: str = "",
    execution_mode: str = "hid_ui_steps",
    preconditions: list[str] | None = None,
    pitfalls: list[str] | None = None,
    source: str = "user_taught",
) -> dict[str, Any]:
    """将用户教导或验证成功的新操作流程沉淀为本地 YAML Playbook（存入 playbooks/local/）。"""
    return await asyncio.to_thread(
        store.learn_playbook,
        title=title,
        platform=platform,
        steps=steps,
        triggers=triggers,
        summary=summary,
        playbook_id=playbook_id,
        execution_mode=execution_mode,
        preconditions=preconditions,
        pitfalls=pitfalls,
        source=source,
    )


@mcp.tool()
async def playbook_record_outcome(
    playbook_id: str,
    success: bool,
    note: str = "",
    new_pitfall: str = "",
) -> dict[str, Any]:
    """记录某条 Playbook 本次执行是否成功，自动调整置信度并补充踩坑说明。"""
    return await asyncio.to_thread(
        store.record_outcome,
        playbook_id=playbook_id,
        success=success,
        note=note,
        new_pitfall=new_pitfall,
    )


@mcp.tool()
async def playbook_delete(playbook_id: str) -> dict[str, Any]:
    """删除一条用户本地沉淀的 Playbook（禁止删除 builtin 内置基线方案）。"""
    return await asyncio.to_thread(store.delete_playbook, playbook_id)


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
