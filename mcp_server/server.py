"""Unified MCP Server exposing Track 1 (HID Hand), Track 2 (Screen Eye), and Playbook Memory.

Layered Execution Routing (L1 -> L2 -> L3):
- L1 (Cloud API / ADB / Direct Protocol): Zero-UI deterministic actions when available
  (e.g., `android_list_apps`, `android_launch_app`, `android_foreground_app`, or plugin APIs).
- L2 (`Cmd+Space` Spotlight + iOS Shortcuts / Deterministic Keyboard Macros): Prefer
  `phone_spotlight_run` (Cmd+Space -> type target/shortcut -> Enter / IME double-Enter)
  over visual home-screen paging whenever launching apps or triggering shortcuts on iOS.
- L3 (Vision + Physical HID): Use `capture_screen` / `scroll_capture_series` ("Eye") paired
  with `phone_tap` / `phone_swipe` / `phone_long_press` / `phone_batch` ("Hand") for
  in-app visual navigation, verification, and `playbook_learn` knowledge distillation.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
import sys
import time
from typing import Any

try:
    from mcp.server.mcpserver import Image, MCPServer as FastMCP
except ImportError:  # Fallback for mcp 1.x
    from mcp.server.fastmcp import FastMCP, Image  # type: ignore[no-redef]

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from host.scroll_controller import DEFAULT_TOUCH_SLOP, ScrollController  # noqa: E402
from mcp_server import android_tools  # noqa: E402
from mcp_server.audit_logger import AuditLogger  # noqa: E402
from mcp_server.clipboard_store import DEFAULT_PUSH_SLOT, ClipboardStore  # noqa: E402
from mcp_server.playbook_store import PlaybookStore  # noqa: E402
from mcp_server.settings_store import (  # noqa: E402
    PlatformSettingsStore,
    extract_device_settings_patch,
)
from mcp_server.transport import XiaoTransport  # noqa: E402
from vision.human_yield_guard import (  # noqa: E402
    HumanYieldGuard,
    make_live_capture_ocr_fn,
)
from vision.recovery_guard import (  # noqa: E402
    InterventionStore,
    attempt_safe_airplay_reconnect,
)
from vision.screen_capture import (  # noqa: E402
    capture_android,
    capture_live_frame,
    capture_window,
    default_live_dir,
    find_latest_live_frame,
    list_targets,
)
from vision.scroll_capture import scroll_capture_series as _scroll_capture_series  # noqa: E402

# MCP stdio uses stdout strictly for JSON-RPC messages; keep logs on stderr.
logging.basicConfig(stream=sys.stderr, level=logging.WARNING)

SERVER_INSTRUCTIONS = """
你是连接到 Seeed Studio XIAO ESP32S3 Plus 物理手机控制硬件的 AI 手机自动化助手，同时拥有“手”（BLE 绝对坐标键鼠 HID + ADB）与“眼”（Android ADB 截屏 + iPhone/投屏窗口抓帧）。

面对用户的自然语言手机控制需求，请严格遵循以下分层路由与闭环原则：
1. 【先查记忆与状态】：优先调用 `playbook_search(query, platform)` 检索已沉淀的操作方案，并调用 `device_status()` 确认当前激活槽位、BLE 连接、ADB 设备与投屏窗口状态。
2. 【分层路由决策（L1 → L2 → L3）】：
   - **L1（直连协议 / Cloud API / ADB）**：有确定 API 或 Android `android_launch_app` / `android_list_apps` 时优先直连执行，零视觉往返。
   - **L2（`Cmd+Space` Spotlight + 快捷指令 / 确定性键盘宏）**：在 iOS 打开应用或触发预置快捷指令时，优先调用 `phone_spotlight_run(query, ime_commit=True)` 一步完成 `Cmd+Space` → 输入名称 → 回车（含中文输入法双回车确认），避免逐轮看图翻页找图标。
   - **L3（视觉感知 + 物理 HID）**：进入应用内复杂页面时，结合 `capture_screen` / `scroll_capture_series` 与 `phone_tap` / `phone_swipe` / `phone_batch` 逐步执行并在关键步骤后截屏验证。
   - 若**不知道如何做**（未命中 Playbook 且仅凭当前屏幕与工具无法确定安全、完整的操作入口/前置快捷指令/业务路径）→ **不要盲目乱点**！向用户简明说明已知状态与缺失信息，直接向用户提问确认具体操作方式。
3. 【边用边沉淀，越用越聪明】：
   - 当用户告诉你正确操作方法，或你通过探索成功完成一个新流程后，立即调用 `playbook_learn(...)` 将触发词、步骤与注意事项保存到本地知识库（`playbooks/local/`）。
   - 每次按 Playbook 执行完任务后，调用 `playbook_record_outcome(playbook_id, success, note, new_pitfall)` 记录成功/失败与新踩坑经验。
4. 【全链路可追溯审计】：
   - 接到一个完整用户需求时，先调用 `session_start(request, platform, analysis, plan, playbook_id)` 记录你的需求解析与计划；
   - 过程中所有 `capture_screen` / `phone_*` / `android_*` / `playbook_*` 调用都会自动写入结构化审计日志与截图快照；
   - 任务结束时调用 `session_finish(status, actual_outcome, lessons)` 生成可追溯的 Markdown 报告与监控台记录。
5. 【高危操作确认】：凡涉及支付、转账、删除/卸载、修改密码或发送重要外部消息，执行最后提交动作前必须先向用户确认。
6. 【坐标系约定】：屏幕与点击滑动统一采用归一化坐标 `0.0..1.0`（左上角 `(0.0, 0.0)`，右下角 `(1.0, 1.0)`）。
""".strip()

mcp = FastMCP("xiao-phone-agent", instructions=SERVER_INSTRUCTIONS)
transport = XiaoTransport()
store = PlaybookStore()
audit = AuditLogger()
settings_store = PlatformSettingsStore()
clipboard_store = ClipboardStore()
_yield_guard: HumanYieldGuard | None = None
_yield_capture_fn: Any = None


async def _guard_before_hid(action_name: str) -> dict[str, Any] | None:
    """When HumanYieldGuard is enabled, freeze HID if user took over phone."""
    if _yield_guard is None or _yield_capture_fn is None:
        return None
    was_yielded, _ = await asyncio.to_thread(
        _yield_guard.ensure_ready,
        _yield_capture_fn,
        action_name=action_name,
    )
    if was_yielded:
        return {
            "ok": False,
            "yield_resumed": True,
            "action": action_name,
            "message": "检测到用户接管手机并已自动避让，用户已切回目标页面；请重新 capture_screen 核对最新界面坐标后再继续。",
        }
    return None


async def _snapshot_after_hid() -> None:
    if _yield_guard is None:
        return
    try:
        await asyncio.sleep(0.4)
        src = find_latest_live_frame(default_live_dir())
        if src is not None:
            await asyncio.to_thread(_yield_guard.record_after_frame, src)
    except Exception:
        pass


@mcp.tool()
async def human_yield_configure(
    enabled: bool = True,
    target_keywords: list[str] | None = None,
    poll_interval_sec: float = 4.0,
    stable_polls: int = 2,
    unexpected_mae_thresh: float = 12.0,
) -> dict[str, Any]:
    """启用/关闭全局被动避让守卫（HumanYieldGuard）；启用后每次 HID 操作前检测用户是否切走或手动滑屏。"""
    global _yield_guard, _yield_capture_fn
    if not enabled:
        _yield_guard = None
        _yield_capture_fn = None
        return {"ok": True, "enabled": False}
    _yield_capture_fn = make_live_capture_ocr_fn(default_live_dir())
    _yield_guard = HumanYieldGuard(
        target_keywords=tuple(k for k in (target_keywords or []) if k.strip()),
        poll_interval_sec=max(0.5, float(poll_interval_sec)),
        stable_polls=max(1, int(stable_polls)),
        unexpected_mae_thresh=max(1.0, float(unexpected_mae_thresh)),
        on_event=lambda ev, info: audit.log_action(ev, info, {"ok": True}, 0, note=str(info.get("reason", ""))),
    )
    return {"ok": True, "enabled": True, **_yield_guard.status()}


@mcp.tool()
async def human_yield_status() -> dict[str, Any]:
    """查询全局被动避让守卫（HumanYieldGuard）当前状态。"""
    if _yield_guard is None:
        return {"ok": True, "enabled": False}
    return {"ok": True, "enabled": True, **_yield_guard.status()}


def _record(
    action: str,
    args: dict[str, Any],
    result: Any,
    started_at: float,
    frame_path: str | None = None,
    note: str = "",
) -> None:
    elapsed_ms = int(round((time.perf_counter() - started_at) * 1000))
    audit.log_action(
        action=action,
        args=args,
        result=result,
        elapsed_ms=elapsed_ms,
        frame_path=frame_path,
        note=note,
    )


@mcp.prompt()
def phone_agent_workflow(goal: str, platform: str = "auto") -> str:
    """标准自然语言手机控制与自学习沉淀工作流提示词。"""
    return (
        f"目标需求：{goal}\n"
        f"目标平台：{platform}\n\n"
        "请按以下步骤处理：\n"
        "1. 调用 `playbook_search`（传入需求描述和平台）及 `device_status` 检查当前记忆与硬件状态。\n"
        "2. 调用 `session_start` 记录用户请求、你的分析结论与执行计划（后续每一步操作和截图会自动审计）。\n"
        "3. 如果命中 Playbook，或可通过 `capture_screen` 明确判断具体操作步骤，请立即执行并在关键步骤后截屏验证；"
        "完成后调用 `playbook_record_outcome` 更新成功次数或补充踩坑经验，并调用 `session_finish` 汇总实际结果。\n"
        "4. 如果无法确定完整、安全的执行路径，不要盲目试错：清晰反馈已知状态与缺少的步骤，请用户告知操作方式；"
        "用户告知或本次验证成功后，调用 `playbook_learn` 将经验沉淀到本地 Playbook 库中，并用 `session_finish` 收尾。\n"
        "5. 涉及支付、删除、改密或对外发送重要信息前，务必先向用户确认。"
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
    t0 = time.perf_counter()
    if slot < 1 or slot > 15:
        res = {"ok": False, "error": "slot must be between 1 and 15"}
    else:
        res = await transport.arequest("set_slot", slot=slot)
    await asyncio.to_thread(_record, "switch_ble_slot", {"slot": slot}, res, t0)
    return res


async def _capture_frame_for_source(
    source: str = "auto",
    target: str = "",
    auto_crop: bool = True,
    max_dim: int = 1280,
) -> tuple[dict[str, Any], str | None]:
    """Capture a single screen frame for capture_screen / verify_capture."""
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
                return (
                    {
                        "ok": False,
                        "error": "no_capture_target_found",
                        "capture_targets": targets,
                        "hint": "未检测到实时后台投屏帧（python -m vision.headless_airplay）、在线 ADB 设备或投屏窗口。详见 docs/screen_capture_setup.md。",
                    },
                    None,
                )
    else:
        return (
            {
                "ok": False,
                "error": f"invalid_source: {source} (expected auto|live|android|window)",
            },
            None,
        )

    res_dict = result.to_dict()
    frame_to_save = (
        result.path if (result.ok and result.path and Path(result.path).is_file()) else None
    )
    return res_dict, frame_to_save


@mcp.tool()
async def capture_screen(
    source: str = "auto",
    target: str = "",
    auto_crop: bool = True,
    max_dim: int = 1280,
) -> Any:
    """抓取当前手机屏幕画面并自动裁掉黑边（source: auto|live|android|window），返回元信息与图像。"""
    t0 = time.perf_counter()
    req_args = {
        "source": source,
        "target": target,
        "auto_crop": auto_crop,
        "max_dim": max_dim,
    }
    res_dict, frame_to_save = await _capture_frame_for_source(
        source=source, target=target, auto_crop=auto_crop, max_dim=max_dim
    )
    await asyncio.to_thread(_record, "capture_screen", req_args, res_dict, t0, frame_to_save)
    payload = json.dumps(res_dict, ensure_ascii=False)
    if frame_to_save:
        return [payload, Image(path=frame_to_save)]
    return payload


@mcp.tool()
async def scroll_capture_series(
    note: str = "",
    source: str = "auto",
    target: str = "",
    out_dir: str = "",
    max_pages: int | None = None,
    x1: float = 0.5,
    y1: float | None = None,
    x2: float = 0.5,
    y2: float | None = None,
    duration_ms: int | None = None,
    hold_end_ms: int | None = None,
    settle_sec: float | None = None,
    top_ignore: float = 0.10,
    bottom_ignore: float = 0.14,
    right_ignore: float = 0.06,
    min_overlap_ratio: float | None = None,
    max_backtracks: int = 2,
    auto_crop: bool = True,
    max_dim: int = 1280,
) -> dict[str, Any]:
    """解耦长列表连续翻页截图原语：自动裁边分析中间内容带，检测触底停机与过冲回拉补拍，输出不可变目录与 manifest.json。"""
    t0 = time.perf_counter()
    st = await asyncio.to_thread(settings_store.get)
    sc_cfg = st["scroll_capture"]
    hid_cfg = st["hid"]
    eff_max_pages = int(sc_cfg["max_pages"]) if max_pages is None else max_pages
    eff_duration_ms = int(sc_cfg["duration_ms"]) if duration_ms is None else duration_ms
    eff_hold_end_ms = int(hid_cfg["swipe_hold_end_ms"]) if hold_end_ms is None else hold_end_ms
    eff_settle_sec = float(sc_cfg["settle_sec"]) if settle_sec is None else settle_sec
    eff_min_overlap = float(sc_cfg["min_overlap_ratio"]) if min_overlap_ratio is None else min_overlap_ratio
    half_span = float(sc_cfg["step_ratio"]) / 2.0
    eff_y1 = round(0.50 + half_span, 4) if y1 is None else y1
    eff_y2 = round(0.50 - half_span, 4) if y2 is None else y2

    req_args: dict[str, Any] = {
        "note": note,
        "source": source,
        "target": target,
        "out_dir": out_dir,
        "max_pages": eff_max_pages,
        "x1": x1,
        "y1": eff_y1,
        "x2": x2,
        "y2": eff_y2,
        "duration_ms": eff_duration_ms,
        "hold_end_ms": eff_hold_end_ms,
        "settle_sec": eff_settle_sec,
        "top_ignore": top_ignore,
        "bottom_ignore": bottom_ignore,
        "right_ignore": right_ignore,
        "min_overlap_ratio": eff_min_overlap,
        "max_backtracks": max_backtracks,
        "auto_crop": auto_crop,
        "max_dim": max_dim,
    }

    def _hid_swipe(
        sx1: float,
        sy1: float,
        sx2: float,
        sy2: float,
        duration_ms: int = 420,
        hold_end_ms: int = 150,
    ) -> dict[str, Any]:
        return transport.request(
            "swipe",
            x1=sx1,
            y1=sy1,
            x2=sx2,
            y2=sy2,
            duration_ms=duration_ms,
            hold_end_ms=hold_end_ms,
        )

    res = await asyncio.to_thread(
        _scroll_capture_series,
        out_dir=out_dir or None,
        source=source,
        target=target,
        note=note,
        max_pages=eff_max_pages,
        x1=x1,
        y1=eff_y1,
        x2=x2,
        y2=eff_y2,
        duration_ms=eff_duration_ms,
        hold_end_ms=eff_hold_end_ms,
        settle_sec=eff_settle_sec,
        top_ignore=top_ignore,
        bottom_ignore=bottom_ignore,
        right_ignore=right_ignore,
        min_overlap_ratio=eff_min_overlap,
        max_backtracks=max_backtracks,
        auto_crop=auto_crop,
        max_dim=max_dim,
        swipe_fn=_hid_swipe,
    )
    await asyncio.to_thread(
        _record, "scroll_capture_series", req_args, res, t0, None, note
    )
    return res


@mcp.tool()
async def phone_tap(
    x: float,
    y: float,
    button: str = "left",
    count: int = 1,
    wake_nudge: bool | None = None,
    pre_delay_ms: int | None = None,
    hold_ms: int | None = None,
) -> dict[str, Any]:
    """在手机屏幕归一化坐标 (x, y) ∈ [0.0, 1.0] 执行物理蓝牙点击（兼容 iOS 辅助触控）。"""
    yield_block = await _guard_before_hid("phone_tap")
    if yield_block is not None:
        return yield_block
    t0 = time.perf_counter()
    hid_cfg = (await asyncio.to_thread(settings_store.get))["hid"]
    eff_nudge = bool(hid_cfg["tap_wake_nudge"]) if wake_nudge is None else wake_nudge
    eff_pre = int(hid_cfg["tap_pre_delay_ms"]) if pre_delay_ms is None else pre_delay_ms
    eff_hold = int(hid_cfg["tap_hold_ms"]) if hold_ms is None else hold_ms
    req_kwargs: dict[str, Any] = {
        "x": x,
        "y": y,
        "button": button,
        "count": count,
        "wake_nudge": eff_nudge,
        "pre_delay_ms": eff_pre,
        "hold_ms": eff_hold,
    }
    res = await transport.arequest("tap", **req_kwargs)
    await asyncio.to_thread(
        _record,
        "phone_tap",
        req_kwargs,
        res,
        t0,
    )
    await _snapshot_after_hid()
    return res


@mcp.tool()
async def phone_long_press(
    x: float, y: float, ms: int = 700, button: str = "left"
) -> dict[str, Any]:
    """在归一化坐标 (x, y) 执行长按（默认 700ms）。"""
    yield_block = await _guard_before_hid("phone_long_press")
    if yield_block is not None:
        return yield_block
    t0 = time.perf_counter()
    res = await transport.arequest("long_press", x=x, y=y, ms=ms, button=button)
    await asyncio.to_thread(
        _record,
        "phone_long_press",
        {"x": x, "y": y, "ms": ms, "button": button},
        res,
        t0,
    )
    await _snapshot_after_hid()
    return res


@mcp.tool()
async def phone_swipe(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    duration_ms: int = 350,
    button: str = "left",
    hold_end_ms: int | None = None,
    profile: str | None = None,
    brake_ms: int | None = None,
) -> dict[str, Any]:
    """从归一化坐标 (x1, y1) 平滑滑动到 (x2, y2)；支持 profile ('linear'|'ease_out'|'fling')、brake_ms 与 hold_end_ms。"""
    yield_block = await _guard_before_hid("phone_swipe")
    if yield_block is not None:
        return yield_block
    t0 = time.perf_counter()
    hid_cfg = (await asyncio.to_thread(settings_store.get))["hid"]
    eff_hold_end = (
        int(hid_cfg["swipe_hold_end_ms"]) if hold_end_ms is None else hold_end_ms
    )
    req_kwargs: dict[str, Any] = {
        "x1": x1,
        "y1": y1,
        "x2": x2,
        "y2": y2,
        "duration_ms": duration_ms,
        "button": button,
        "hold_end_ms": eff_hold_end,
    }
    if profile is not None:
        req_kwargs["profile"] = profile
    if brake_ms is not None:
        req_kwargs["brake_ms"] = int(brake_ms)
    res = await transport.arequest("swipe", **req_kwargs)
    await asyncio.to_thread(
        _record,
        "phone_swipe",
        req_kwargs,
        res,
        t0,
    )
    await _snapshot_after_hid()
    return res


@mcp.tool()
async def phone_scroll(
    mode: str = "precise",
    dy: float = 0.30,
    direction: str = "down",
    intensity: str = "medium",
    count: int = 1,
    x: float = 0.5,
    slop: float = DEFAULT_TOUCH_SLOP,
    brake_ms: int = 140,
    hold_end_ms: int = 60,
    settle_sec: float = 0.65,
) -> dict[str, Any]:
    """双模式列表滚动：mode='precise' 执行零惯性定距滚动（dy>0 向下，dy<0 向上），mode='fast' 执行弹道惯性快滑。"""
    t0 = time.perf_counter()
    req_args: dict[str, Any] = {
        "mode": mode,
        "dy": dy,
        "direction": direction,
        "intensity": intensity,
        "count": count,
        "x": x,
        "slop": slop,
        "brake_ms": brake_ms,
        "hold_end_ms": hold_end_ms,
        "settle_sec": settle_sec,
    }
    mode_norm = (mode or "precise").strip().lower()

    def _run_scroll() -> dict[str, Any]:
        ctrl = ScrollController(transport.request)
        if mode_norm == "fast":
            return ctrl.fast_scroll(
                direction=direction,
                intensity=intensity,
                count=count,
                x=x,
                settle_sec=settle_sec,
            )
        if mode_norm == "precise":
            return ctrl.precise_scroll(
                dy=dy,
                x=x,
                slop=slop,
                brake_ms=brake_ms,
                hold_end_ms=hold_end_ms,
            )
        return {"ok": False, "error": f"unsupported_scroll_mode: {mode}"}

    res = await asyncio.to_thread(_run_scroll)
    await asyncio.to_thread(_record, "phone_scroll", req_args, res, t0)
    return res


@mcp.tool()
async def phone_goto(x: float, y: float) -> dict[str, Any]:
    """将绝对坐标鼠标指针移动到 (x, y) ∈ [0.0, 1.0]（不点击）。"""
    t0 = time.perf_counter()
    res = await transport.arequest("mouse_goto", x=x, y=y)
    await asyncio.to_thread(_record, "phone_goto", {"x": x, "y": y}, res, t0)
    return res


@mcp.tool()
async def phone_type_text(text: str) -> dict[str, Any]:
    """通过蓝牙 HID 键盘输入英文、数字与常用 ASCII 符号文本。"""
    t0 = time.perf_counter()
    res = await transport.arequest("key_text", text=text, timeout=25.0)
    await asyncio.to_thread(_record, "phone_type_text", {"text": text}, res, t0)
    return res


@mcp.tool()
async def phone_key_tap(
    key: str, mods: list[str] | None = None
) -> dict[str, Any]:
    """发送单键或组合快捷键，例如 key='SPACE', mods=['CMD'] 或 key='ENTER'。"""
    yield_block = await _guard_before_hid("phone_key_tap")
    if yield_block is not None:
        return yield_block
    t0 = time.perf_counter()
    res = await transport.arequest("key_tap", key=key, mods=mods or [])
    await asyncio.to_thread(
        _record, "phone_key_tap", {"key": key, "mods": mods or []}, res, t0
    )
    await _snapshot_after_hid()
    return res


@mcp.tool()
async def phone_batch(steps: list[dict[str, Any]]) -> dict[str, Any]:
    """按顺序批量执行多个 HID 动作与 wait 步骤，减少往返延迟。"""
    yield_block = await _guard_before_hid("phone_batch")
    if yield_block is not None:
        return yield_block
    t0 = time.perf_counter()
    res = await transport.arequest("hid_batch", steps=steps, timeout=30.0)
    await asyncio.to_thread(_record, "phone_batch", {"steps": steps}, res, t0)
    await _snapshot_after_hid()
    return res


@mcp.tool()
async def phone_spotlight_run(
    query: str,
    ime_commit: bool = True,
    verify_capture: bool = False,
    spotlight_wait_sec: float = 0.45,
    search_wait_sec: float = 0.45,
    ime_commit_wait_sec: float = 0.18,
    launch_wait_sec: float = 1.0,
    source: str = "auto",
    target: str = "",
    max_dim: int = 1280,
) -> Any:
    """L2 确定性启动/快捷指令原语：发送 Cmd+Space 唤起 Spotlight，输入名称并回车执行（ime_commit=True 时发送双回车以兼容 iOS 拼音输入法）。"""
    t0 = time.perf_counter()
    clean_query = (query or "").strip()
    req_args: dict[str, Any] = {
        "query": clean_query,
        "ime_commit": bool(ime_commit),
        "verify_capture": bool(verify_capture),
        "spotlight_wait_sec": spotlight_wait_sec,
        "search_wait_sec": search_wait_sec,
        "ime_commit_wait_sec": ime_commit_wait_sec,
        "launch_wait_sec": launch_wait_sec,
        "source": source,
        "target": target,
        "max_dim": max_dim,
    }
    if not clean_query:
        err_res = {"ok": False, "error": "query_required", "steps": []}
        await asyncio.to_thread(_record, "phone_spotlight_run", req_args, err_res, t0)
        return err_res

    executed: list[dict[str, Any]] = []

    async def _run_hid(label: str, cmd: str, **kwargs: Any) -> dict[str, Any]:
        r = await transport.arequest(cmd, **kwargs)
        executed.append({"step": label, "cmd": cmd, "ok": bool(r.get("ok"))})
        return r

    r_spot = await _run_hid("open_spotlight", "key_tap", key="SPACE", mods=["CMD"])
    if not r_spot.get("ok"):
        out = {
            "ok": False,
            "error": r_spot.get("error") or "spotlight_hotkey_failed",
            "query": clean_query,
            "steps": executed,
        }
        await asyncio.to_thread(_record, "phone_spotlight_run", req_args, out, t0)
        return out

    if spotlight_wait_sec > 0:
        await asyncio.sleep(min(5.0, float(spotlight_wait_sec)))

    r_type = await _run_hid(
        "type_query", "key_text", text=clean_query, timeout=25.0
    )
    if not r_type.get("ok"):
        out = {
            "ok": False,
            "error": r_type.get("error") or "spotlight_type_failed",
            "query": clean_query,
            "steps": executed,
        }
        await asyncio.to_thread(_record, "phone_spotlight_run", req_args, out, t0)
        return out

    if search_wait_sec > 0:
        await asyncio.sleep(min(5.0, float(search_wait_sec)))

    r_enter1 = await _run_hid("enter_primary", "key_tap", key="ENTER")
    if not r_enter1.get("ok"):
        out = {
            "ok": False,
            "error": r_enter1.get("error") or "spotlight_enter_failed",
            "query": clean_query,
            "steps": executed,
        }
        await asyncio.to_thread(_record, "phone_spotlight_run", req_args, out, t0)
        return out

    enter_count = 1
    if ime_commit:
        if ime_commit_wait_sec > 0:
            await asyncio.sleep(min(3.0, float(ime_commit_wait_sec)))
        r_enter2 = await _run_hid("enter_ime_commit", "key_tap", key="ENTER")
        if not r_enter2.get("ok"):
            out = {
                "ok": False,
                "error": r_enter2.get("error") or "spotlight_ime_commit_failed",
                "query": clean_query,
                "enter_count": enter_count,
                "steps": executed,
            }
            await asyncio.to_thread(_record, "phone_spotlight_run", req_args, out, t0)
            return out
        enter_count = 2

    out_res: dict[str, Any] = {
        "ok": True,
        "query": clean_query,
        "ime_commit": bool(ime_commit),
        "enter_count": enter_count,
        "steps": executed,
    }
    frame_to_save: str | None = None
    if verify_capture:
        if launch_wait_sec > 0:
            await asyncio.sleep(min(10.0, float(launch_wait_sec)))
        cap_dict, frame_to_save = await _capture_frame_for_source(
            source=source, target=target, auto_crop=True, max_dim=max_dim
        )
        out_res["capture"] = cap_dict

    await asyncio.to_thread(
        _record, "phone_spotlight_run", req_args, out_res, t0, frame_to_save
    )
    if frame_to_save:
        return [json.dumps(out_res, ensure_ascii=False), Image(path=frame_to_save)]
    return out_res


@mcp.tool()
async def android_list_apps(
    third_party_only: bool = True, keyword: str = "", serial: str = ""
) -> dict[str, Any]:
    """通过 ADB 获取 Android 手机已安装应用包名清单（支持第三方过滤与关键字匹配）。"""
    t0 = time.perf_counter()
    res = await asyncio.to_thread(
        android_tools.list_installed_apps,
        serial=serial,
        third_party_only=third_party_only,
        keyword=keyword,
    )
    await asyncio.to_thread(
        _record,
        "android_list_apps",
        {"third_party_only": third_party_only, "keyword": keyword, "serial": serial},
        res,
        t0,
    )
    return res


@mcp.tool()
async def android_launch_app(package: str, serial: str = "") -> dict[str, Any]:
    """通过 ADB 直接启动指定包名的 Android 应用。"""
    t0 = time.perf_counter()
    res = await asyncio.to_thread(
        android_tools.launch_app, package=package, serial=serial
    )
    await asyncio.to_thread(
        _record, "android_launch_app", {"package": package, "serial": serial}, res, t0
    )
    return res


@mcp.tool()
async def android_foreground_app(serial: str = "") -> dict[str, Any]:
    """通过 ADB 获取当前 Android 前台包名与 Activity。"""
    t0 = time.perf_counter()
    res = await asyncio.to_thread(android_tools.get_foreground_app, serial=serial)
    await asyncio.to_thread(
        _record, "android_foreground_app", {"serial": serial}, res, t0
    )
    return res


@mcp.tool()
async def playbook_search(
    query: str, platform: str = "any", limit: int = 5
) -> dict[str, Any]:
    """检索与自然语言需求匹配的内置及本地沉淀 Playbook；未命中时返回反馈询问指引。"""
    t0 = time.perf_counter()
    res = await asyncio.to_thread(
        store.search_playbooks, query=query, platform=platform, limit=limit
    )
    await asyncio.to_thread(
        _record,
        "playbook_search",
        {"query": query, "platform": platform, "limit": limit},
        res,
        t0,
    )
    return res


@mcp.tool()
async def playbook_list(
    platform: str = "any", scope: str = "all"
) -> dict[str, Any]:
    """列出内置、外部挂载插件与本地沉淀的 Playbook 方案（scope: all|builtin|local|plugin）。"""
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
    t0 = time.perf_counter()
    res = await asyncio.to_thread(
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
    await asyncio.to_thread(
        _record,
        "playbook_learn",
        {"title": title, "platform": platform, "playbook_id": playbook_id},
        res,
        t0,
    )
    return res


@mcp.tool()
async def playbook_record_outcome(
    playbook_id: str,
    success: bool,
    note: str = "",
    new_pitfall: str = "",
) -> dict[str, Any]:
    """记录某条 Playbook 本次执行是否成功，自动调整置信度并补充踩坑说明。"""
    t0 = time.perf_counter()
    res = await asyncio.to_thread(
        store.record_outcome,
        playbook_id=playbook_id,
        success=success,
        note=note,
        new_pitfall=new_pitfall,
    )
    await asyncio.to_thread(
        _record,
        "playbook_record_outcome",
        {"playbook_id": playbook_id, "success": success, "new_pitfall": new_pitfall},
        res,
        t0,
        None,
        note,
    )
    return res


@mcp.tool()
async def playbook_delete(playbook_id: str) -> dict[str, Any]:
    """删除一条用户本地沉淀的 Playbook（禁止删除 builtin 内置基线方案）。"""
    return await asyncio.to_thread(store.delete_playbook, playbook_id)


@mcp.tool()
async def phone_check_connection(attempt_reconnect: bool = False) -> str:
    """Check BLE HID link, AirPlay live frame health, active intervention popup, and optionally run safe reconnect."""
    t0 = time.perf_counter()
    st = await asyncio.to_thread(settings_store.get)
    rec_cfg = st.get("recovery", {})
    stale_thresh = int(rec_cfg.get("stale_frame_timeout_sec", 15))
    cfg = await transport.arequest("config_get", timeout=4.0)
    live_dir = default_live_dir()
    frame_path, age_sec = await asyncio.to_thread(find_latest_live_frame, live_dir)
    if frame_path is None and age_sec is None:
        airplay_status = "no_frames"
    elif age_sec is not None and age_sec <= stale_thresh:
        airplay_status = "live"
    else:
        airplay_status = "stale"

    inv_store = InterventionStore(log_dir=audit.sessions_dir.parent)
    intervention = await asyncio.to_thread(inv_store.get_active)

    reconnect_res: dict[str, Any] | None = None
    if attempt_reconnect:
        rc = await asyncio.to_thread(
            attempt_safe_airplay_reconnect,
            transport,
            live_dir,
            rec_cfg,
            open_picker_even_if_blind=True,
        )
        reconnect_res = rc.to_dict()

    payload: dict[str, Any] = {
        "ok": True,
        "ble": {
            "connected": bool(cfg.get("ble_connected")),
            "encrypted": bool(cfg.get("ble_encrypted")),
            "slot": cfg.get("ble_slot"),
        },
        "airplay": {
            "status": airplay_status,
            "frame_age_sec": age_sec,
            "stale_threshold_sec": stale_thresh,
            "live_dir": str(live_dir),
        },
        "intervention": intervention,
        "reconnect": reconnect_res,
    }
    await asyncio.to_thread(
        _record, "phone_check_connection", {"attempt_reconnect": attempt_reconnect}, payload, t0
    )
    return json.dumps(payload, ensure_ascii=False)


@mcp.tool()
async def phone_keep_awake(
    enabled: bool | None = None,
    mode: str | None = None,
    interval_sec: int | None = None,
    ttl_sec: int | None = None,
    jitter: int | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    """控制开发板蓝牙防锁屏保活（Keep-Awake）：默认使用无副作用 Left Ctrl 修饰键脉冲防锁屏（支持 key_ctrl/key_f15/mouse/both）。"""
    t0 = time.perf_counter()
    patch: dict[str, Any] = {}
    if enabled is not None:
        patch["enabled"] = enabled
    if mode is not None:
        patch["mode"] = mode
    if interval_sec is not None:
        patch["interval_sec"] = interval_sec
    if ttl_sec is not None:
        patch["ttl_sec"] = ttl_sec
    if jitter is not None:
        patch["jitter"] = jitter
    st = await asyncio.to_thread(
        settings_store.update if patch else settings_store.get,
        *([{"keep_awake": patch}] if patch else []),
    )
    ka = st["keep_awake"]
    req_kwargs: dict[str, Any] = {
        "enabled": bool(ka["enabled"]) if enabled is None else bool(enabled),
        "mode": str(ka.get("mode", "key_ctrl")),
        "interval_sec": int(ka["interval_sec"]),
        "ttl_sec": int(ka["ttl_sec"]),
        "jitter": int(ka["jitter"]),
        "persist": bool(persist),
    }
    res = await transport.arequest("keep_awake", timeout=5.0, **req_kwargs)
    if isinstance(res, dict) and res.get("ok"):
        confirmed_patch = extract_device_settings_patch(res)
        if confirmed_patch:
            await asyncio.to_thread(settings_store.update, confirmed_patch)
    await asyncio.to_thread(_record, "phone_keep_awake", req_kwargs, res, t0)
    return res


@mcp.tool()
async def platform_settings_get() -> dict[str, Any]:
    """读取本机持久化的平台运行参数（Keep-Awake、HID 默认值、长列表抓拍、监控台设置）。"""
    t0 = time.perf_counter()
    st = await asyncio.to_thread(settings_store.get)
    res = {"ok": True, "path": str(settings_store.path), "settings": st}
    await asyncio.to_thread(_record, "platform_settings_get", {}, res, t0)
    return res


@mcp.tool()
async def platform_settings_update(
    patch: dict[str, Any] | None = None,
    reset: bool = False,
    apply_to_device: bool = False,
) -> dict[str, Any]:
    """更新本机平台设置（自动类型校验与边界钳位），可选同步下发到 XIAO 开发板 NVS。"""
    t0 = time.perf_counter()
    if reset:
        updated = await asyncio.to_thread(settings_store.reset)
    else:
        updated = await asyncio.to_thread(settings_store.update, patch or {})

    res: dict[str, Any] = {
        "ok": True,
        "path": str(settings_store.path),
        "settings": updated,
    }
    if apply_to_device:
        ka = updated["keep_awake"]
        hid = updated["hid"]
        ka_res, hid_res = await asyncio.gather(
            transport.arequest(
                "keep_awake",
                timeout=4.0,
                enabled=bool(ka["enabled"]),
                interval_sec=int(ka["interval_sec"]),
                ttl_sec=int(ka["ttl_sec"]),
                jitter=int(ka["jitter"]),
                persist=True,
            ),
            transport.arequest(
                "hid_config_set",
                timeout=4.0,
                tap_wake_nudge=bool(hid["tap_wake_nudge"]),
                tap_pre_delay_ms=int(hid["tap_pre_delay_ms"]),
                tap_hold_ms=int(hid["tap_hold_ms"]),
                swipe_hold_end_ms=int(hid["swipe_hold_end_ms"]),
            ),
        )
        confirmed_patch: dict[str, dict[str, Any]] = {}
        if isinstance(ka_res, dict) and ka_res.get("ok"):
            confirmed_patch.update(extract_device_settings_patch(ka_res))
        if isinstance(hid_res, dict) and hid_res.get("ok"):
            confirmed_patch.update(extract_device_settings_patch(hid_res))
        if confirmed_patch:
            res["settings"] = await asyncio.to_thread(settings_store.update, confirmed_patch)
        res["device_sync"] = {
            "ok": bool(ka_res.get("ok") and hid_res.get("ok")),
            "keep_awake": ka_res,
            "hid": hid_res,
        }

    await asyncio.to_thread(
        _record,
        "platform_settings_update",
        {"patch": patch or {}, "reset": reset, "apply_to_device": apply_to_device},
        res,
        t0,
    )
    return res


@mcp.tool()
async def phone_clipboard_set(content: str, slot: int = 1) -> dict[str, Any]:
    """将大段中文/代码/链接写入平台共享文本剪贴板指定槽位（1..10），方便手机端在 /clipboard 页面一键复制。"""
    t0 = time.perf_counter()
    try:
        updated = await asyncio.to_thread(clipboard_store.set_slot, int(slot), content)
        res = {
            "ok": True,
            "slot": updated["id"],
            "length": len(updated["content"]),
            "truncated": bool(updated.get("truncated", False)),
            "updated_at": updated["updated_at"],
            "path": str(clipboard_store.path),
        }
    except ValueError as exc:
        res = {"ok": False, "error": str(exc)}
    await asyncio.to_thread(
        _record,
        "phone_clipboard_set",
        {"slot": slot, "length": len(content or "")},
        res,
        t0,
    )
    return res


@mcp.tool()
async def phone_clipboard_get(slot: int = 0) -> dict[str, Any]:
    """读取共享文本剪贴板指定槽位（1..10）；slot=0 时返回全部 10 个槽位摘要与内容。"""
    t0 = time.perf_counter()
    try:
        sid = int(slot)
        if sid == 0:
            slots = await asyncio.to_thread(clipboard_store.list_slots)
            active_push_slot = await asyncio.to_thread(clipboard_store.get_active_push_slot_id)
            res = {
                "ok": True,
                "active_push_slot": active_push_slot,
                "non_empty_count": sum(1 for item in slots if item.get("content")),
                "slots": slots,
                "path": str(clipboard_store.path),
            }
        else:
            item = await asyncio.to_thread(clipboard_store.get_slot, sid)
            res = {
                "ok": True,
                "slot": item["id"],
                "content": item["content"],
                "length": len(item["content"]),
                "updated_at": item["updated_at"],
                "path": str(clipboard_store.path),
            }
    except ValueError as exc:
        res = {"ok": False, "error": str(exc)}
    await asyncio.to_thread(
        _record,
        "phone_clipboard_get",
        {"slot": slot},
        {"ok": res.get("ok"), "error": res.get("error")},
        t0,
    )
    return res


@mcp.tool()
async def phone_clipboard_push(
    content: str | None = None,
    slot: int = DEFAULT_PUSH_SLOT,
    shortcut: str = "ClipPull",
    ime_commit: bool = True,
    trigger_hid: bool = True,
    spotlight_wait_sec: float = 0.45,
    search_wait_sec: float = 0.45,
    ime_commit_wait_sec: float = 0.18,
) -> dict[str, Any]:
    """主动推送指定槽位（默认 1）到大段文本共享剪贴板，设置 active_push_slot 并可选通过 Spotlight 触发手机端快捷指令（只写入手机系统剪贴板，不自动粘贴，不清空槽位）。"""
    t0 = time.perf_counter()
    clean_shortcut = (shortcut or "").strip() or "ClipPull"
    req_args = {
        "slot": slot,
        "has_content": content is not None,
        "length": len(content) if content is not None else None,
        "shortcut": clean_shortcut,
        "ime_commit": bool(ime_commit),
        "trigger_hid": bool(trigger_hid),
    }
    if isinstance(slot, bool):
        res: dict[str, Any] = {"ok": False, "error": "invalid_slot_id"}
        await asyncio.to_thread(_record, "phone_clipboard_push", req_args, res, t0)
        return res

    try:
        sid = clipboard_store._validate_slot_id(slot)
        if content is not None:
            slot_data = await asyncio.to_thread(clipboard_store.set_slot, sid, content)
        else:
            slot_data = await asyncio.to_thread(clipboard_store.get_slot, sid)
    except ValueError as exc:
        res = {"ok": False, "error": str(exc)}
        await asyncio.to_thread(_record, "phone_clipboard_push", req_args, res, t0)
        return res

    if not slot_data.get("content"):
        res = {"ok": False, "error": "slot_empty", "slot": sid}
        await asyncio.to_thread(_record, "phone_clipboard_push", req_args, res, t0)
        return res

    await asyncio.to_thread(clipboard_store.set_active_push_slot, sid)

    spot_res: Any = None
    spot_ok = True
    if trigger_hid:
        spot_res = await phone_spotlight_run(
            query=clean_shortcut,
            ime_commit=ime_commit,
            verify_capture=False,
            spotlight_wait_sec=spotlight_wait_sec,
            search_wait_sec=search_wait_sec,
            ime_commit_wait_sec=ime_commit_wait_sec,
        )
        spot_ok = isinstance(spot_res, dict) and bool(spot_res.get("ok"))

    res = {
        "ok": spot_ok,
        "slot": sid,
        "active_push_slot": sid,
        "length": len(slot_data["content"]),
        "truncated": bool(slot_data.get("truncated", False)),
        "shortcut": clean_shortcut,
        "triggered_hid": bool(trigger_hid),
        "spotlight": spot_res,
        "path": str(clipboard_store.path),
    }
    if not spot_ok and isinstance(spot_res, dict) and spot_res.get("error"):
        res["error"] = spot_res["error"]
    await asyncio.to_thread(_record, "phone_clipboard_push", req_args, res, t0)
    return res


@mcp.tool()
async def session_start(
    request: str,
    platform: str = "ios",
    analysis: str = "",
    plan: str = "",
    playbook_id: str = "",
) -> dict[str, Any]:
    """开启一次结构化执行审计会话，记录用户需求、AI 分析判断与拟定执行计划；若启用会话自动保活则同步开启。"""
    res = await asyncio.to_thread(
        audit.start_session,
        request=request,
        platform=platform,
        analysis=analysis,
        plan=plan,
        playbook_id=playbook_id,
    )
    try:
        ka = (await asyncio.to_thread(settings_store.get))["keep_awake"]
        if ka.get("auto_on_session") and not ka.get("enabled"):
            await transport.arequest(
                "keep_awake",
                timeout=3.0,
                enabled=True,
                interval_sec=int(ka["interval_sec"]),
                ttl_sec=int(ka["ttl_sec"]),
                jitter=int(ka["jitter"]),
                persist=False,
            )
    except Exception:
        pass
    return res


@mcp.tool()
async def session_finish(
    status: str = "completed",
    actual_outcome: str = "",
    lessons: str = "",
    session_id: str = "",
) -> dict[str, Any]:
    """结束当前（或指定）审计会话并生成 Markdown 复盘报告；若启用会话自动保活则同步关闭。"""
    res = await asyncio.to_thread(
        audit.finish_session,
        status=status,
        actual_outcome=actual_outcome,
        lessons=lessons,
        session_id=session_id,
    )
    try:
        ka = (await asyncio.to_thread(settings_store.get))["keep_awake"]
        if ka.get("auto_on_session") and not ka.get("enabled"):
            await transport.arequest("keep_awake", timeout=3.0, enabled=False, persist=False)
    except Exception:
        pass
    return res


@mcp.tool()
async def session_history(limit: int = 10, session_id: str = "") -> dict[str, Any]:
    """查询历史审计会话摘要列表，或传入 session_id 查看单次完整分析与每一步执行明细。"""
    if session_id:
        detail = await asyncio.to_thread(audit.get_session, session_id)
        if not detail:
            return {"ok": False, "error": f"session_not_found: {session_id}"}
        return {"ok": True, "session": detail}
    items = await asyncio.to_thread(audit.list_sessions, limit=limit)
    return {"ok": True, "count": len(items), "sessions": items}


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
