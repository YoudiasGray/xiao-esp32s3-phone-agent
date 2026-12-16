"""On-demand localhost Live Monitor & Audit Inspector for background AirPlay."""

from __future__ import annotations

import argparse
import hmac
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import sys
import threading
import time
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from mcp_server.audit_logger import AuditLogger  # noqa: E402
from mcp_server.clipboard_store import (  # noqa: E402
    DEFAULT_PUSH_SLOT,
    MAX_CLIPBOARD_SLOTS,
    MAX_CLIPBOARD_TEXT_LEN,
    ClipboardStore,
)
from mcp_server.settings_store import (  # noqa: E402
    PlatformSettingsStore,
    extract_device_settings_patch,
)
from vision.recovery_guard import (  # noqa: E402
    InterventionStore,
    attempt_safe_airplay_reconnect,
)
from vision.screen_capture import (  # noqa: E402
    default_live_dir,
    find_latest_live_frame,
)

SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
TOKEN_COOKIE_NAME = "xiao_monitor_token"
DEFAULT_CLIPBOARD_PULL_SHORTCUT = "ClipPull"


def is_loopback_address(addr: str) -> bool:
    """Return True if addr is an IPv4/IPv6 loopback address (including IPv4-mapped IPv6)."""
    if not addr:
        return False
    host = addr.split("%", 1)[0].strip()
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped.is_loopback
    return ip.is_loopback


def detect_lan_ipv4(preferred_peer_ip: str = "") -> str:
    """Detect local LAN IPv4 matching the OS routing table (optionally preferring peer's subnet)."""
    candidates: list[str] = []
    peer = (preferred_peer_ip or "").strip()
    if peer:
        try:
            ip_obj = ipaddress.ip_address(peer)
            if isinstance(ip_obj, ipaddress.IPv4Address) and not ip_obj.is_loopback:
                candidates.append(peer)
        except ValueError:
            pass
    for probe in ("192.168.1.1", "10.255.255.255", "8.8.8.8"):
        if probe not in candidates:
            candidates.append(probe)

    for probe in candidates:
        sock: socket.socket | None = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.settimeout(0.2)
            sock.connect((probe, 80))
            local_ip = sock.getsockname()[0]
            if (
                local_ip
                and not is_loopback_address(local_ip)
                and not local_ip.startswith("169.254.")
            ):
                return local_ip
        except OSError:
            continue
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
    return ""


def resolve_monitor_advertise_url(
    port: int,
    bind_host: str = "127.0.0.1",
    explicit_url: str = "",
    peer_ip: str = "",
) -> str:
    """Resolve the PC monitor base URL that iPhone/ESP32 should redirect to."""
    raw = (explicit_url or "").strip()
    if not raw:
        raw = os.environ.get("XIAO_MONITOR_PUBLIC_URL", "").strip()
    if raw:
        return raw.rstrip("/")
    host = (bind_host or "").strip()
    if host not in ("", "0.0.0.0", "::", "*") and not is_loopback_address(host):
        return f"http://{host}:{int(port)}"
    lan_ip = detect_lan_ipv4(preferred_peer_ip=peer_ip)
    if not lan_ip:
        return ""
    return f"http://{lan_ip}:{int(port)}"


def report_monitor_url_to_device(
    monitor_url: str = "",
    *,
    port: int = 8765,
    bind_host: str = "127.0.0.1",
    persist: bool = True,
    device_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Best-effort report of PC monitor base URL to ESP32 (`set_monitor_url`)."""
    def _call(cmd: str, **params: Any) -> dict[str, Any]:
        if device_fn is not None:
            res = device_fn({"cmd": cmd, **params})
            return res if isinstance(res, dict) else {"ok": bool(res)}
        from mcp_server.transport import XiaoTransport

        return XiaoTransport().request(cmd, timeout=4.0, **params)

    peer_ip = ""
    has_override = bool((monitor_url or "").strip() or os.environ.get("XIAO_MONITOR_PUBLIC_URL", "").strip())
    host_clean = (bind_host or "").strip()
    needs_probe = (not has_override) and (host_clean in ("", "0.0.0.0", "::", "*") or is_loopback_address(host_clean))
    if needs_probe:
        try:
            info = _call("get_monitor_url")
            if isinstance(info, dict) and info.get("ok"):
                wifi_ip = str(info.get("wifi_ip") or "").strip()
                ap_ip = str(info.get("ap_ip") or "").strip() if info.get("ap_active") else ""
                peer_ip = wifi_ip or ap_ip
        except Exception:
            peer_ip = ""

    url = resolve_monitor_advertise_url(
        port=port,
        bind_host=bind_host,
        explicit_url=monitor_url,
        peer_ip=peer_ip,
    )
    if not url:
        return {"ok": False, "error": "lan_ip_unavailable"}

    try:
        res = _call("set_monitor_url", url=url, persist=bool(persist))
    except Exception as exc:
        return {"ok": False, "url": url, "peer_ip": peer_ip, "error": str(exc)}

    return {
        "ok": bool(res.get("ok")),
        "url": url,
        "peer_ip": peer_ip,
        "device_response": res,
    }


TOKEN_GATE_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>XIAO Phone Agent — 局域网访问验证</title>
<style>
  body { margin:0; min-height:100vh; display:flex; align-items:center; justify-content:center;
         background:#0b1120; color:#f8fafc; font-family:system-ui,-apple-system,sans-serif; padding:16px; }
  .box { width:100%; max-width:380px; background:#111827; border:1px solid #1e293b;
         border-radius:12px; padding:22px; box-sizing:border-box; }
  h1 { margin:0 0 8px 0; font-size:1.1rem; color:#38bdf8; }
  p { margin:0 0 14px 0; font-size:.86rem; color:#94a3b8; line-height:1.5; }
  input { width:100%; box-sizing:border-box; padding:10px 12px; border-radius:8px;
          border:1px solid #334155; background:#0f172a; color:#f8fafc; font-size:.95rem; margin-bottom:12px; }
  button { width:100%; padding:10px 12px; border-radius:8px; border:1px solid #3b82f6;
           background:#1d4ed8; color:#fff; font-size:.92rem; cursor:pointer; }
  .err { margin-bottom:12px; padding:8px 10px; border-radius:8px; background:#450a0a;
         border:1px solid #dc2626; color:#fecaca; font-size:.82rem; }
</style>
</head>
<body>
<div class="box">
  <h1>XIAO Phone Agent 实时监控台</h1>
  <p>当前为局域网访问，请输入访问口令（Token）后查看手机画面与审计记录。本机访问无需口令。</p>
  __ERROR_BLOCK__
  <form method="get" action="/">
    <input type="password" name="token" placeholder="请输入访问口令 (Token)" autofocus required>
    <button type="submit">验证并进入</button>
  </form>
</div>
</body>
</html>
"""

LAN_DISABLED_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>XIAO Phone Agent — 局域网访问未开放</title>
<style>
  body { margin:0; min-height:100vh; display:flex; align-items:center; justify-content:center;
         background:#0b1120; color:#f8fafc; font-family:system-ui,-apple-system,sans-serif; padding:16px; }
  .box { width:100%; max-width:400px; background:#111827; border:1px solid #7f1d1d;
         border-radius:12px; padding:22px; box-sizing:border-box; }
  h1 { margin:0 0 8px 0; font-size:1.1rem; color:#f87171; }
  p { margin:0; font-size:.88rem; color:#cbd5e1; line-height:1.6; }
</style>
</head>
<body>
<div class="box">
  <h1>局域网访问未开放</h1>
  <p>当前仅允许本机访问监控台；如需从局域网查看，请先在宿主机浏览器的本机页面右上角开启「局域网访问」开关。</p>
</div>
</body>
</html>
"""

MONITOR_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>XIAO Phone Agent — 实时画面与审计控制台</title>
<style>
  :root {
    --bg: #0b1120; --card: #111827; --border: #1e293b; --text: #f8fafc;
    --muted: #94a3b8; --accent: #38bdf8; --ok: #22c55e; --warn: #f59e0b; --err: #ef4444;
  }
  * { box-sizing: border-box; }
  body { margin: 0; padding: 16px; background: var(--bg); color: var(--text); font-family: system-ui,-apple-system,sans-serif; }
  .header { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; margin-bottom: 14px; }
  .header h1 { margin: 0; font-size: 1.15rem; color: var(--accent); }
  .controls { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
  button { background: #1d4ed8; color: #fff; border: 1px solid #3b82f6; border-radius: 8px; padding: 6px 12px; cursor: pointer; font: inherit; font-size: .85rem; }
  button.sec { background: #1e293b; border-color: #334155; }
  .pill { font-size: .78rem; padding: 4px 10px; border-radius: 999px; background: #0f172a; border: 1px solid var(--border); color: var(--muted); }
  .pill.ok { color: var(--ok); border-color: #16a34a66; }
  .pill.warn { color: var(--warn); border-color: #f59e0b66; }
  .pill.err { color: var(--err); border-color: #dc262666; }
  button.ok { background: #15803d; border-color: #22c55e; }
  button.danger { background: #991b1b; border-color: #dc2626; }
  .modal-backdrop { position: fixed; inset: 0; background: rgba(2, 6, 23, 0.78); display: none; align-items: center; justify-content: center; padding: 16px; z-index: 999; }
  .modal-backdrop.show { display: flex; }
  .modal { width: 100%; max-width: 500px; background: #111827; border: 2px solid #f59e0b; border-radius: 14px; padding: 20px; box-shadow: 0 20px 50px rgba(0,0,0,0.65); display: grid; gap: 12px; }
  .modal h3 { margin: 0; font-size: 1.08rem; color: #fbbf24; }
  .modal p { margin: 0; font-size: .88rem; color: #e2e8f0; line-height: 1.55; }
  .modal-meta { font-size: .8rem; color: #94a3b8; background: #0f172a; border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px; }
  .modal-actions { display: flex; flex-wrap: wrap; gap: 8px; }
  .nav { display: flex; gap: 6px; align-items: center; }
  .nav a { text-decoration: none; font-size: .82rem; padding: 5px 11px; border-radius: 8px; border: 1px solid var(--border); color: var(--muted); background: #0f172a; }
  .nav a.active { color: var(--text); border-color: var(--accent); background: #0ea5e922; }
  .layout { display: grid; grid-template-columns: minmax(300px, 430px) 1fr; gap: 16px; align-items: start; }
  @media (max-width: 900px) { .layout { grid-template-columns: 1fr; } }
  .card { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 14px; }
  .card h2 { margin: 0 0 10px 0; font-size: .98rem; color: var(--accent); }
  .stage { position: relative; background: #020617; border: 1px solid var(--border); border-radius: 10px; min-height: 320px; display: flex; align-items: center; justify-content: center; overflow: hidden; }
  .stage.remote-active { border: 2px solid #22c55e; box-shadow: 0 0 0 3px rgba(34,197,94,0.22); cursor: crosshair; user-select: none; touch-action: none; }
  .stage img { display: block; width: 100%; height: auto; }
  .stage canvas { position: absolute; inset: 0; width: 100%; height: 100%; pointer-events: none; }
  .remote-panel { margin-top: 10px; padding: 10px; border-radius: 10px; background: #0f172a; border: 1px solid var(--border); display: none; gap: 8px; }
  .remote-panel.visible { display: grid; }
  .remote-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; }
  .remote-pad { padding: 10px 12px; border-radius: 8px; border: 1px dashed #334155; background: #020617; color: var(--muted); font-size: .82rem; line-height: 1.5; outline: none; cursor: pointer; }
  .remote-pad.armed { border: 1.5px solid #22c55e; color: #dcfce7; background: rgba(5,46,22,0.45); }
  .remote-bar { display: flex; gap: 6px; flex-wrap: wrap; align-items: center; }
  .remote-bar button { padding: 4px 9px; font-size: .78rem; }
  .remote-text-row { display: flex; gap: 6px; align-items: center; }
  .remote-text-row input { flex: 1; min-width: 0; padding: 6px 9px; border-radius: 6px; border: 1px solid #334155; background: #020617; color: var(--text); font: inherit; font-size: .82rem; }
  .empty { color: var(--muted); padding: 24px; text-align: center; font-size: .86rem; line-height: 1.6; }
  .meta-box { margin-top: 10px; padding: 8px 10px; border-radius: 8px; background: #0f172a; border: 1px solid var(--border); font-size: .82rem; line-height: 1.5; }
  .kv-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 8px; margin-bottom: 10px; }
  .kv { background: #0f172a; border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px; font-size: .82rem; }
  .kv b { display: block; color: var(--muted); font-size: .74rem; margin-bottom: 2px; }
  .steps { display: grid; gap: 8px; max-height: 360px; overflow-y: auto; margin-top: 8px; }
  .step { background: #0f172a; border: 1px solid var(--border); border-radius: 8px; padding: 9px 10px; font-size: .82rem; }
  .step.fail { border-color: #dc262688; }
  .step-head { display: flex; justify-content: space-between; gap: 8px; font-weight: 600; }
  .step-args { color: var(--muted); font-family: ui-monospace,monospace; font-size: .76rem; margin-top: 4px; word-break: break-all; }
  .step img { margin-top: 6px; max-height: 140px; border-radius: 6px; border: 1px solid var(--border); cursor: pointer; }
  .sessions { display: grid; gap: 6px; max-height: 220px; overflow-y: auto; margin-top: 8px; }
  .sess { padding: 8px 10px; background: #0f172a; border: 1px solid var(--border); border-radius: 8px; cursor: pointer; font-size: .82rem; }
  .sess:hover, .sess.active { border-color: var(--accent); }
</style>
</head>
<body>
<div class="header">
  <div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap">
    <h1>XIAO Phone Agent — 实时监控 & 审计排查台</h1>
    <nav class="nav">
      <a href="/" class="active">实时监控与审计</a>
      <a href="/clipboard">共享剪贴板</a>
      <a href="/settings">平台设置</a>
    </nav>
  </div>
  <div class="controls">
    <span id="liveBadge" class="pill">LIVE: 等待画面</span>
    <span id="healthBadge" class="pill">重连状态：正常</span>
    <span id="keepAwakeBadge" class="pill" title="防锁屏保活状态">保活：关闭</span>
    <button id="mirrorBtn" class="sec" onclick="triggerSafeMirror()" title="安全拉开控制中心镜像面板（不盲点）">拉开镜像面板</button>
    <button id="remoteToggleBtn" class="sec" style="display:none" onclick="toggleRemoteControl()" title="启用后所有键盘按键与画面点击直接发送给 iPhone">接管手机键鼠：已关闭</button>
    <button id="keepAwakeQuickBtn" class="sec" style="display:none" onclick="quickToggleKeepAwake()">开启保活</button>
    <button id="lanToggleBtn" class="sec" style="display:none" onclick="toggleLanAccess()">局域网访问：已关闭</button>
    <button id="pauseBtn" class="sec" onclick="togglePause()">暂停刷新</button>
    <button id="overlayBtn" class="sec" onclick="toggleOverlay()">隐藏操作标注</button>
    <button class="sec" onclick="refreshAll()">立即刷新</button>
  </div>
</div>

<div id="interventionModal" class="modal-backdrop">
  <div class="modal">
    <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
      <h3 id="intTitle">等待人工确认</h3>
      <span id="intTimer" class="pill warn">剩余 --s</span>
    </div>
    <p id="intDetail">检测到设备异常或等待操作确认。</p>
    <div id="intMeta" class="modal-meta">步骤：-</div>
    <div class="modal-actions">
      <button class="ok" onclick="sendDecision('retry')">我已处理，继续执行</button>
      <button class="sec" onclick="sendDecision('extend')">延长等待 +120s</button>
      <button class="sec" onclick="sendDecision('hid_open_mirror')">拉开镜像面板 (不盲点)</button>
      <button class="danger" onclick="sendDecision('abort')">立即中止任务</button>
    </div>
  </div>
</div>

<div class="layout">
  <div class="card">
    <h2>1. 手机实时画面 + 最新动作标注</h2>
    <div class="stage" id="stage">
      <img id="liveImg" alt="iPhone Live Screen" draggable="false" style="display:none">
      <canvas id="overlayCanvas"></canvas>
      <div id="emptyHint" class="empty">
        当前后台尚未收到投屏画面。<br>
        请确认已启动 <code>python -m vision.headless_airplay</code> 并在 iPhone 控制中心 → 屏幕镜像点击 <b>XIAO-Phone-Agent</b>。
      </div>
    </div>
    <div id="latestBox" class="meta-box">最近动作：暂无</div>
    <div id="remotePanel" class="remote-panel">
      <div class="remote-head">
        <span style="font-weight:600;font-size:.86rem;color:#38bdf8">手机实时键鼠接管（仅作用于 iPhone）</span>
        <span id="remoteStatus" class="pill">未接管</span>
      </div>
      <div id="remoteKeyPad" tabindex="0" class="remote-pad" onclick="if(isLocalhost && !remoteActive) setRemoteActive(true);">
        点击右上「接管手机键鼠」或点击此处激活后，键盘输入与上方画面点击/拖拽将<b>仅通过蓝牙发送给 iPhone</b>，不会触发当前 PC 浏览器操作；按 <b>Ctrl+Shift+Esc</b> 或再点按钮立即退出。
      </div>
      <div class="remote-bar">
        <label style="display:flex;align-items:center;gap:4px;font-size:.78rem;color:var(--muted);cursor:pointer">
          <input id="ctrlAsCmd" type="checkbox"> Ctrl 映射为 iOS ⌘
        </label>
        <button class="sec" onclick="sendQuickKey('SPACE',['CMD'])">⌘Space 搜索</button>
        <button class="sec" onclick="sendQuickKey('SPACE',['CTRL'])">⌃Space 切输入法</button>
        <button class="sec" onclick="sendQuickKey('CAPSLOCK',[])">CapsLock</button>
        <button class="sec" onclick="sendQuickKey('h',['CMD'])">⌘H 主屏</button>
        <button class="sec" onclick="sendQuickKey('ENTER',[])">Enter</button>
        <button class="sec" onclick="sendQuickKey('BACKSPACE',[])">退格</button>
        <button class="sec" onclick="sendQuickKey('ESC',[])">Esc</button>
      </div>
      <div class="remote-text-row">
        <input id="remoteTextInput" type="text" placeholder="批量发送 ASCII 英文/数字/网址/密码到手机…">
        <button class="ok" onclick="sendBatchText()">发送文本</button>
      </div>
    </div>
  </div>

  <div style="display:grid;gap:14px">
    <div class="card">
      <h2>2. 请求分析与执行明细</h2>
      <div id="sessionMeta" class="kv-grid"></div>
      <div id="sessionAnalysis" class="meta-box">选择右侧或下方历史会话查看“请求 → 分析决策 → 执行步骤 → 实际结果”。</div>
      <div class="steps" id="stepsList"></div>
    </div>

    <div class="card">
      <h2>3. 历史会话审计记录</h2>
      <div class="sessions" id="sessionsList"></div>
    </div>
  </div>
</div>

<script>
const $ = id => document.getElementById(id);
let paused = false;
let showOverlay = true;
let overlayInitialized = false;
let selectedSessionId = '';
let latestOverlay = null;
let lanEnabled = false;
let keepAwakeEnabled = false;
let refreshMs = 700;
let refreshTimer = null;
let activeIntervention = null;
let isLocalhost = false;
let remoteActive = false;
let remoteDrag = null;
let remoteFeedback = null;
let hidQueue = Promise.resolve();

const MODIFIER_CODES = new Set([
  'ShiftLeft', 'ShiftRight', 'ControlLeft', 'ControlRight',
  'AltLeft', 'AltRight', 'MetaLeft', 'MetaRight',
]);

const CODE_KEY_MAP = {
  Enter: 'ENTER', NumpadEnter: 'ENTER',
  Escape: 'ESC', Backspace: 'BACKSPACE', Tab: 'TAB', Space: 'SPACE',
  CapsLock: 'CAPSLOCK', Delete: 'DELETE',
  Home: 'HOME', End: 'END', PageUp: 'PAGEUP', PageDown: 'PAGEDOWN',
  ArrowUp: 'UP', ArrowDown: 'DOWN', ArrowLeft: 'LEFT', ArrowRight: 'RIGHT',
  Minus: '-', Equal: '=', BracketLeft: '[', BracketRight: ']', Backslash: '\\',
  Semicolon: ';', Quote: "'", Backquote: '`', Comma: ',', Period: '.', Slash: '/',
  NumpadDivide: '/', NumpadMultiply: '*', NumpadSubtract: '-', NumpadAdd: '+', NumpadDecimal: '.',
};

function mapEventToHidKey(e) {
  const c = e.code || '';
  if (/^Key[A-Z]$/.test(c)) return c.slice(3).toLowerCase();
  if (/^Digit[0-9]$/.test(c)) return c.slice(5);
  if (/^Numpad[0-9]$/.test(c)) return c.slice(6);
  if (/^F([1-9]|1[0-2])$/.test(c)) return c;
  if (CODE_KEY_MAP[c]) return CODE_KEY_MAP[c];
  if (e.key && e.key.length === 1 && e.key.charCodeAt(0) >= 32 && e.key.charCodeAt(0) <= 126) {
    return e.key === ' ' ? 'SPACE' : e.key.toLowerCase();
  }
  return null;
}

function enqueueHid(payload) {
  hidQueue = hidQueue.then(async () => {
    try {
      const r = await fetch('/api/remote/hid', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const d = await r.json().catch(() => ({}));
      const st = $('remoteStatus');
      if (r.ok && d.ok) {
        st.textContent = remoteActive ? `已接管：已发送 ${payload.action}` : '未接管';
        st.className = remoteActive ? 'pill ok' : 'pill';
      } else {
        const err = (d.result && d.result.error) || d.error || ('HTTP ' + r.status);
        st.textContent = `发送失败：${err}`;
        st.className = 'pill err';
      }
    } catch (err) {
      const st = $('remoteStatus');
      st.textContent = `网络错误：${err}`;
      st.className = 'pill err';
    }
  });
  return hidQueue;
}

function setRemoteActive(on) {
  const next = !!(on && isLocalhost);
  if (next === remoteActive) return;
  remoteActive = next;
  const btn = $('remoteToggleBtn');
  const stage = $('stage');
  const pad = $('remoteKeyPad');
  const st = $('remoteStatus');
  if (remoteActive) {
    btn.textContent = '接管手机键鼠：已开启（点击退出）';
    btn.style.background = '#15803d';
    btn.style.borderColor = '#22c55e';
    stage.classList.add('remote-active');
    pad.classList.add('armed');
    st.textContent = '已接管：键盘/画面仅控制 iPhone';
    st.className = 'pill ok';
    pad.focus({ preventScroll: true });
    scheduleRefresh();
  } else {
    btn.textContent = '接管手机键鼠：已关闭';
    btn.style.background = '';
    btn.style.borderColor = '';
    stage.classList.remove('remote-active');
    pad.classList.remove('armed');
    st.textContent = '未接管';
    st.className = 'pill';
    remoteDrag = null;
    fetch('/api/remote/release', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: '{}',
    }).catch(() => {});
    scheduleRefresh();
  }
  drawOverlay();
}

function toggleRemoteControl() {
  setRemoteActive(!remoteActive);
}

function sendQuickKey(key, mods) {
  if (!isLocalhost) return;
  enqueueHid({ action: 'key_tap', key, mods: mods || [] });
  if (remoteActive) $('remoteKeyPad').focus({ preventScroll: true });
}

function sendBatchText() {
  if (!isLocalhost) return;
  const inp = $('remoteTextInput');
  const text = inp.value;
  if (!text) return;
  enqueueHid({ action: 'key_text', text });
  inp.value = '';
  if (remoteActive) $('remoteKeyPad').focus({ preventScroll: true });
}

function stageCoords(e) {
  const img = $('liveImg');
  const rect = img.getBoundingClientRect();
  if (!rect.width || !rect.height) return null;
  const x = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
  const y = Math.max(0, Math.min(1, (e.clientY - rect.top) / rect.height));
  return { x: Number(x.toFixed(4)), y: Number(y.toFixed(4)) };
}

function renderIntervention(inv, airplayHealth) {
  const hBadge = $('healthBadge');
  if (inv && inv.status === 'pending') {
    hBadge.textContent = '状态：等待确认';
    hBadge.className = 'pill warn';
  } else if (airplayHealth && airplayHealth.status === 'live') {
    hBadge.textContent = 'AirPlay：在线';
    hBadge.className = 'pill ok';
  } else if (airplayHealth && airplayHealth.status === 'stale') {
    hBadge.textContent = 'AirPlay：画面停滞 (' + (airplayHealth.frame_age_sec ?? '-') + 's)';
    hBadge.className = 'pill warn';
  } else {
    hBadge.textContent = 'AirPlay：未推流';
    hBadge.className = 'pill';
  }

  activeIntervention = inv && inv.status === 'pending' ? inv : null;
  const modal = $('interventionModal');
  if (!activeIntervention) {
    modal.className = 'modal-backdrop';
    return;
  }
  modal.className = 'modal-backdrop show';
  $('intTitle').textContent = activeIntervention.title || '等待人工确认';
  $('intDetail').textContent = activeIntervention.detail || '';
  $('intTimer').textContent = '剩余 ' + (activeIntervention.remaining_sec ?? 0) + 's';
  $('intMeta').textContent =
    `任务：${activeIntervention.task_name || '-'} ｜ 步骤：${activeIntervention.step_name || '-'} ｜ 类型：${activeIntervention.kind || '-'}`;
}

async function sendDecision(decision) {
  if (!activeIntervention) return;
  const r = await fetch('/api/intervention/decision', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ id: activeIntervention.id, decision, extend_sec: 120 }),
  });
  if (r.ok) {
    await refreshAll();
  }
}

async function triggerSafeMirror() {
  const r = await fetch('/api/reconnect_airplay', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({}),
  });
  const d = await r.json().catch(() => ({}));
  const rc = d.reconnect || d;
  $('latestBox').textContent =
    `安全镜像检测：${rc.action_taken || '-'} (${rc.reason || rc.error || r.status})`;
  await refreshAll();
}

function togglePause() {
  paused = !paused;
  $('pauseBtn').textContent = paused ? '恢复刷新' : '暂停刷新';
  if (!paused) scheduleRefresh();
}

function updateKeepAwakeUI(ka, mon) {
  keepAwakeEnabled = !!(ka && ka.enabled);
  const badge = $('keepAwakeBadge');
  const devSync = mon && mon.device_sync ? mon.device_sync : null;
  const outOfSync = !!(devSync && devSync.in_sync === false);
  const ttlNum = Number(ka && ka.ttl_sec != null ? ka.ttl_sec : 0);
  const ttlLabel = ttlNum === 0 ? '永久' : `${ttlNum}s`;
  let text = keepAwakeEnabled
    ? `保活：开启 (${(ka && ka.interval_sec) || 18}s·${ttlLabel})`
    : '保活：关闭';
  if (outOfSync) {
    text += ' · 未同步芯片';
  }
  badge.textContent = text;
  badge.className = 'pill ' + (outOfSync ? 'warn' : (keepAwakeEnabled ? 'ok' : ''));
  const qbtn = $('keepAwakeQuickBtn');
  if (mon && mon.is_localhost) {
    qbtn.style.display = 'inline-block';
    qbtn.textContent = keepAwakeEnabled ? '关闭保活' : '开启保活';
  } else {
    qbtn.style.display = 'none';
  }
}

async function quickToggleKeepAwake() {
  const r = await fetch('/api/keep_awake', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ enabled: !keepAwakeEnabled, apply_to_device: true, persist: true }),
  });
  if (r.ok) {
    await refreshAll();
  }
}

function updateLanButton(mon) {
  isLocalhost = !!(mon && mon.is_localhost);
  const rBtn = $('remoteToggleBtn');
  const rPanel = $('remotePanel');
  if (isLocalhost) {
    rBtn.style.display = 'inline-block';
    rPanel.classList.add('visible');
  } else {
    rBtn.style.display = 'none';
    rPanel.classList.remove('visible');
    if (remoteActive) setRemoteActive(false);
  }
  const btn = $('lanToggleBtn');
  if (!mon || !mon.is_localhost || !mon.can_serve_lan) {
    btn.style.display = 'none';
    return;
  }
  btn.style.display = 'inline-block';
  lanEnabled = !!mon.lan_enabled;
  if (lanEnabled) {
    btn.textContent = '局域网访问：已开启（点击关闭）';
    btn.style.background = '#15803d';
    btn.style.borderColor = '#22c55e';
  } else {
    btn.textContent = '局域网访问：已关闭（点击开启）';
    btn.style.background = '';
    btn.style.borderColor = '';
  }
}

async function toggleLanAccess() {
  const r = await fetch('/api/lan_access', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ enabled: !lanEnabled }),
  });
  if (r.ok) {
    await refreshAll();
  }
}

function toggleOverlay() {
  showOverlay = !showOverlay;
  $('overlayBtn').textContent = showOverlay ? '隐藏操作标注' : '显示操作标注';
  drawOverlay();
}

function drawOverlay() {
  const img = $('liveImg');
  const canvas = $('overlayCanvas');
  if (img.style.display === 'none' || !img.clientWidth || !img.clientHeight) {
    canvas.width = 0; canvas.height = 0; return;
  }
  canvas.width = img.clientWidth;
  canvas.height = img.clientHeight;
  const ctx = canvas.getContext('2d');
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  const w = canvas.width, h = canvas.height;

  if (showOverlay && latestOverlay) {
    ctx.strokeStyle = '#ef4444';
    ctx.fillStyle = 'rgba(239, 68, 68, 0.22)';
    ctx.lineWidth = 3;

    if (latestOverlay.type === 'tap' || latestOverlay.type === 'long_press' || latestOverlay.type === 'goto') {
      const cx = latestOverlay.x * w, cy = latestOverlay.y * h;
      const r = latestOverlay.type === 'long_press' ? 24 : 16;
      ctx.beginPath(); ctx.arc(cx, cy, r, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
      ctx.beginPath();
      ctx.moveTo(cx - r - 8, cy); ctx.lineTo(cx + r + 8, cy);
      ctx.moveTo(cx, cy - r - 8); ctx.lineTo(cx, cy + r + 8);
      ctx.stroke();
    } else if (latestOverlay.type === 'swipe') {
      const x1 = latestOverlay.x1 * w, y1 = latestOverlay.y1 * h;
      const x2 = latestOverlay.x2 * w, y2 = latestOverlay.y2 * h;
      ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke();
      ctx.beginPath(); ctx.arc(x1, y1, 7, 0, Math.PI * 2); ctx.fill();
      const ang = Math.atan2(y2 - y1, x2 - x1);
      ctx.beginPath();
      ctx.moveTo(x2, y2);
      ctx.lineTo(x2 - 14 * Math.cos(ang - 0.45), y2 - 14 * Math.sin(ang - 0.45));
      ctx.lineTo(x2 - 14 * Math.cos(ang + 0.45), y2 - 14 * Math.sin(ang + 0.45));
      ctx.closePath(); ctx.fillStyle = '#ef4444'; ctx.fill();
    }

    if (latestOverlay.label) {
      ctx.font = 'bold 12px system-ui,sans-serif';
      const textW = ctx.measureText(latestOverlay.label).width;
      ctx.fillStyle = 'rgba(2, 6, 23, 0.85)';
      ctx.fillRect(8, 8, textW + 16, 24);
      ctx.fillStyle = '#f8fafc';
      ctx.fillText(latestOverlay.label, 16, 24);
    }
  }

  const preview = remoteDrag
    ? { type: 'swipe', x1: remoteDrag.x1, y1: remoteDrag.y1, x2: remoteDrag.x2, y2: remoteDrag.y2 }
    : remoteFeedback;
  if (preview) {
    ctx.strokeStyle = '#22c55e';
    ctx.fillStyle = 'rgba(34, 197, 94, 0.25)';
    ctx.lineWidth = 3;
    if (preview.type === 'swipe') {
      ctx.beginPath();
      ctx.moveTo(preview.x1 * w, preview.y1 * h);
      ctx.lineTo(preview.x2 * w, preview.y2 * h);
      ctx.stroke();
      ctx.beginPath(); ctx.arc(preview.x2 * w, preview.y2 * h, 8, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
    } else {
      ctx.beginPath(); ctx.arc(preview.x * w, preview.y * h, 14, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
    }
  }
}

async function fetchLiveFrame(latestMeta) {
  if (!latestMeta || !latestMeta.live_frame || !latestMeta.live_frame.available) {
    $('liveImg').style.display = 'none';
    $('emptyHint').style.display = 'block';
    $('liveBadge').textContent = 'LIVE: 无信号';
    $('liveBadge').className = 'pill';
    drawOverlay();
    return;
  }
  $('liveBadge').textContent = 'LIVE: 在线 (' + (latestMeta.live_frame.age_sec ?? 0) + 's)';
  $('liveBadge').className = 'pill ok';
  const img = $('liveImg');
  img.onload = () => {
    img.style.display = 'block';
    $('emptyHint').style.display = 'none';
    drawOverlay();
  };
  img.src = '/api/live.jpg?t=' + Date.now();
}

function renderSession(s) {
  if (!s) return;
  const kvs = [
    ['会话 ID', s.session_id || '-'],
    ['状态 / 平台', (s.status || '-') + ' / ' + (s.platform || '-')],
    ['命中 Playbook', s.playbook_id || '无'],
    ['总步数', String(s.step_count || 0)],
  ];
  $('sessionMeta').innerHTML = kvs.map(([k, v]) => `<div class="kv"><b>${k}</b>${v}</div>`).join('');
  $('sessionAnalysis').innerHTML =
    `<b>请求：</b>${s.request || '-'}<br>` +
    `<b>分析与策略：</b>${s.analysis || '-'}<br>` +
    `<b>执行计划：</b>${s.plan || '-'}<br>` +
    `<b>实际结果：</b>${s.actual_outcome || '进行中'}<br>` +
    `<b>复盘经验：</b>${s.lessons || '-'}`;

  const steps = s.steps || [];
  $('stepsList').innerHTML = steps.map(st => `
    <div class="step ${st.ok ? '' : 'fail'}">
      <div class="step-head">
        <span>#${st.seq} ${st.action} (${st.ok ? 'OK' : 'FAIL'})</span>
        <span style="color:var(--muted)">${st.elapsed_ms || 0} ms</span>
      </div>
      <div class="step-args">参数: ${JSON.stringify(st.args || {})} | 摘要: ${st.summary || '-'}</div>
      ${st.note ? `<div class="step-args">备注: ${st.note}</div>` : ''}
      ${st.frame_file ? `<img src="/api/sessions/${encodeURIComponent(s.session_id)}/frames/${encodeURIComponent(st.frame_file)}" onclick="window.open(this.src,'_blank')">` : ''}
    </div>`).join('') || '<div class="empty">暂无操作步骤</div>';
}

async function selectSession(sid) {
  selectedSessionId = sid;
  const r = await fetch('/api/sessions/' + encodeURIComponent(sid));
  if (r.ok) {
    renderSession(await r.json());
    refreshSessionsList();
  }
}

async function refreshSessionsList() {
  const r = await fetch('/api/sessions');
  if (!r.ok) return;
  const d = await r.json();
  const list = d.sessions || [];
  if (!selectedSessionId && list.length > 0) {
    selectedSessionId = list[0].session_id;
    const sr = await fetch('/api/sessions/' + encodeURIComponent(selectedSessionId));
    if (sr.ok) renderSession(await sr.json());
  }
  $('sessionsList').innerHTML = list.map(item => `
    <div class="sess ${item.session_id === selectedSessionId ? 'active' : ''}" onclick="selectSession('${item.session_id}')">
      <div><b>${item.request || item.session_id}</b> <span class="pill">${item.status} · ${item.step_count} 步</span></div>
      <div style="color:var(--muted);font-size:.75rem;margin-top:2px">${item.started_at} | Playbook: ${item.playbook_id || '-'}</div>
    </div>`).join('') || '<div class="empty">暂无执行审计记录</div>';
}

async function refreshAll() {
  const r = await fetch('/api/latest');
  if (r.ok) {
    const latest = await r.json();
    updateLanButton(latest.monitor);
    const st = latest.settings || {};
    updateKeepAwakeUI(st.keep_awake || {}, latest.monitor);
    if (st.monitor) {
      if (typeof st.monitor.refresh_ms === 'number' && st.monitor.refresh_ms >= 250) {
        refreshMs = st.monitor.refresh_ms;
      }
      if (!overlayInitialized && typeof st.monitor.show_overlay_default === 'boolean') {
        overlayInitialized = true;
        showOverlay = st.monitor.show_overlay_default;
        $('overlayBtn').textContent = showOverlay ? '隐藏操作标注' : '显示操作标注';
      }
    }
    const act = latest.latest_action || {};
    latestOverlay = act.overlay || null;
    $('latestBox').textContent = act.action
      ? `最近动作: [${act.ok ? 'OK' : 'FAIL'}] ${act.action} (${act.summary || ''}) @ ${act.timestamp || ''}`
      : '最近动作：暂无';
    renderIntervention(latest.intervention, latest.airplay_health);
    fetchLiveFrame(latest);
    if (act.session_id && (!selectedSessionId || selectedSessionId === act.session_id)) {
      selectedSessionId = act.session_id;
      const sr = await fetch('/api/sessions/' + encodeURIComponent(selectedSessionId));
      if (sr.ok) renderSession(await sr.json());
    }
  }
  await refreshSessionsList();
}

function scheduleRefresh() {
  if (refreshTimer) clearTimeout(refreshTimer);
  const interval = remoteActive ? Math.min(refreshMs, 300) : refreshMs;
  refreshTimer = setTimeout(async () => {
    if (!paused) {
      await refreshAll();
    }
    scheduleRefresh();
  }, interval);
}

window.addEventListener('keydown', (e) => {
  if (!remoteActive) return;
  if (e.ctrlKey && e.shiftKey && e.code === 'Escape') {
    e.preventDefault();
    e.stopPropagation();
    setRemoteActive(false);
    return;
  }
  if (document.activeElement === $('remoteTextInput')) {
    if (e.code === 'Enter') {
      e.preventDefault();
      sendBatchText();
    }
    return;
  }
  if (activeIntervention) return;
  e.preventDefault();
  e.stopPropagation();
  if (MODIFIER_CODES.has(e.code)) return;
  const key = mapEventToHidKey(e);
  if (!key) return;
  if (e.repeat && (key === 'CAPSLOCK' || key === 'ESC' || key === 'ENTER')) return;
  const mods = [];
  if (e.shiftKey) mods.push('SHIFT');
  if (e.altKey) mods.push('ALT');
  const mapCtrlCmd = $('ctrlAsCmd').checked;
  if (e.metaKey || (e.ctrlKey && mapCtrlCmd)) mods.push('CMD');
  else if (e.ctrlKey) mods.push('CTRL');
  enqueueHid({ action: 'key_tap', key, mods });
}, true);

(function initStageRemote() {
  const stage = $('stage');
  stage.addEventListener('contextmenu', (e) => {
    if (remoteActive) e.preventDefault();
  });
  stage.addEventListener('pointerdown', (e) => {
    if (!remoteActive || e.button !== 0) return;
    const pt = stageCoords(e);
    if (!pt) return;
    e.preventDefault();
    stage.setPointerCapture(e.pointerId);
    remoteDrag = { pointerId: e.pointerId, x1: pt.x, y1: pt.y, x2: pt.x, y2: pt.y, t0: performance.now() };
    $('remoteKeyPad').focus({ preventScroll: true });
    drawOverlay();
  });
  stage.addEventListener('pointermove', (e) => {
    if (!remoteDrag || e.pointerId !== remoteDrag.pointerId) return;
    const pt = stageCoords(e);
    if (!pt) return;
    remoteDrag.x2 = pt.x;
    remoteDrag.y2 = pt.y;
    drawOverlay();
  });
  const finishDrag = (e, cancelled) => {
    if (!remoteDrag || e.pointerId !== remoteDrag.pointerId) return;
    const drag = remoteDrag;
    remoteDrag = null;
    if (cancelled) { drawOverlay(); return; }
    const dt = performance.now() - drag.t0;
    const dist = Math.hypot(drag.x2 - drag.x1, drag.y2 - drag.y1);
    if (dist >= 0.035) {
      const dur = Math.max(180, Math.min(900, Math.round(dt)));
      enqueueHid({ action: 'swipe', x1: drag.x1, y1: drag.y1, x2: drag.x2, y2: drag.y2, duration_ms: dur });
      remoteFeedback = { type: 'swipe', x1: drag.x1, y1: drag.y1, x2: drag.x2, y2: drag.y2 };
    } else if (dt >= 480) {
      const ms = Math.max(500, Math.min(1500, Math.round(dt)));
      enqueueHid({ action: 'long_press', x: drag.x1, y: drag.y1, ms });
      remoteFeedback = { type: 'tap', x: drag.x1, y: drag.y1 };
    } else {
      enqueueHid({ action: 'tap', x: drag.x1, y: drag.y1 });
      remoteFeedback = { type: 'tap', x: drag.x1, y: drag.y1 };
    }
    drawOverlay();
    setTimeout(() => { remoteFeedback = null; drawOverlay(); }, 550);
  };
  stage.addEventListener('pointerup', (e) => finishDrag(e, false));
  stage.addEventListener('pointercancel', (e) => finishDrag(e, true));
})();

refreshAll().then(scheduleRefresh);
window.addEventListener('resize', drawOverlay);
</script>
</body>
</html>
"""

SETTINGS_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>XIAO Phone Agent — 平台设置</title>
<style>
  :root {
    --bg: #0b1120; --card: #111827; --border: #1e293b; --text: #f8fafc;
    --muted: #94a3b8; --accent: #38bdf8; --ok: #22c55e; --warn: #f59e0b; --err: #ef4444;
  }
  * { box-sizing: border-box; }
  body { margin: 0; padding: 16px; background: var(--bg); color: var(--text); font-family: system-ui,-apple-system,sans-serif; }
  .wrap { max-width: 1020px; margin: 0 auto; display: grid; gap: 14px; }
  .header { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; }
  .header h1 { margin: 0; font-size: 1.15rem; color: var(--accent); }
  .nav { display: flex; gap: 6px; align-items: center; }
  .nav a { text-decoration: none; font-size: .82rem; padding: 5px 11px; border-radius: 8px; border: 1px solid var(--border); color: var(--muted); background: #0f172a; }
  .nav a.active { color: var(--text); border-color: var(--accent); background: #0ea5e922; }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 14px; }
  .card { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 14px; display: grid; gap: 10px; align-content: start; }
  .card h2 { margin: 0; font-size: .98rem; color: var(--accent); }
  .desc { margin: 0; font-size: .8rem; color: var(--muted); line-height: 1.5; }
  label.field { display: flex; justify-content: space-between; align-items: center; gap: 10px; font-size: .85rem; padding: 7px 10px; background: #0f172a; border: 1px solid var(--border); border-radius: 8px; }
  label.field span.hint { display: block; font-size: .74rem; color: var(--muted); }
  input[type="number"], input[type="text"] { width: 132px; padding: 6px 8px; border-radius: 6px; border: 1px solid #334155; background: #020617; color: var(--text); font: inherit; }
  input[type="checkbox"] { width: 18px; height: 18px; accent-color: var(--accent); cursor: pointer; }
  .actions { display: flex; gap: 10px; flex-wrap: wrap; align-items: center; }
  button { background: #1d4ed8; color: #fff; border: 1px solid #3b82f6; border-radius: 8px; padding: 8px 14px; cursor: pointer; font: inherit; font-size: .86rem; font-weight: 500; }
  button.ok { background: #15803d; border-color: #22c55e; }
  button.sec { background: #1e293b; border-color: #334155; }
  button.danger { background: #991b1b; border-color: #dc2626; }
  button:disabled { opacity: 0.45; cursor: not-allowed; }
  .banner { padding: 10px 12px; border-radius: 8px; font-size: .84rem; border: 1px solid var(--border); background: #0f172a; color: var(--muted); display: none; }
  .banner.show { display: block; }
  .banner.ok { border-color: #16a34a88; color: #bbf7d0; background: #052e16; }
  .banner.warn { border-color: #d9770688; color: #fde68a; background: #451a03; }
  .banner.err { border-color: #dc262688; color: #fecaca; background: #450a0a; }
</style>
</head>
<body>
<div class="wrap">
  <div class="header">
    <div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap">
      <h1>XIAO Phone Agent — 平台设置</h1>
      <nav class="nav">
        <a href="/">实时监控与审计</a>
        <a href="/clipboard">共享剪贴板</a>
        <a href="/settings" class="active">平台设置</a>
      </nav>
    </div>
    <span id="hostBadge" style="font-size:.78rem;color:var(--muted)">加载中...</span>
  </div>

  <div id="statusMsg" class="banner"></div>

  <div class="grid">
    <div class="card">
      <h2>1. 防锁屏保活 (Keep-Awake)</h2>
      <p class="desc">参数与开关保存在 ESP32 NVS（断电重启与升级固件后仍保留），并与 PC 端双向同步；开启后在 BLE 已加密连接且空闲时微幅唤醒指针避免锁屏。</p>
      <label class="field">
        <div>启用保活<span class="hint">立即切换并持久化到芯片 NVS</span></div>
        <input id="ka_enabled" type="checkbox">
      </label>
      <label class="field">
        <div>会话期间自动保活<span class="hint">仅当常驻保活关闭时，在会话起止临时开关</span></div>
        <input id="ka_auto_on_session" type="checkbox">
      </label>
      <label class="field">
        <div>保活间隔 (秒)<span class="hint">范围 5 .. 300</span></div>
        <input id="ka_interval_sec" type="number" min="5" max="300" step="1">
      </label>
      <label class="field">
        <div>自动过期 TTL (秒)<span class="hint">范围 0 .. 86400（默认 0，永久保活不自动过期）</span></div>
        <input id="ka_ttl_sec" type="number" min="0" max="86400" step="10">
      </label>
      <label class="field">
        <div>微扰动幅度 (raw)<span class="hint">范围 1 .. 256（原始坐标 0..32767）</span></div>
        <input id="ka_jitter" type="number" min="1" max="256" step="1">
      </label>
    </div>

    <div class="card">
      <h2>2. HID 默认手势参数</h2>
      <p class="desc">同步写入本机配置与 ESP32 NVS，作为 phone_tap / phone_swipe 缺省参数。</p>
      <label class="field">
        <div>Tap 唤醒微扰动 (wake_nudge)<span class="hint">先 ±64 唤醒 iOS AssistiveTouch 再定位点击</span></div>
        <input id="hid_tap_wake_nudge" type="checkbox">
      </label>
      <label class="field">
        <div>Tap 落点静置延时 (ms)<span class="hint">范围 10 .. 500</span></div>
        <input id="hid_tap_pre_delay_ms" type="number" min="10" max="500" step="5">
      </label>
      <label class="field">
        <div>Tap 按下持续时间 (ms)<span class="hint">范围 15 .. 500</span></div>
        <input id="hid_tap_hold_ms" type="number" min="15" max="500" step="5">
      </label>
      <label class="field">
        <div>Swipe 末端停顿 (ms)<span class="hint">范围 0 .. 1000（抬手前按住防惯性过冲）</span></div>
        <input id="hid_swipe_hold_end_ms" type="number" min="0" max="1000" step="10">
      </label>
    </div>

    <div class="card">
      <h2>3. 长列表抓拍默认参数 (Scroll Capture)</h2>
      <p class="desc">控制 scroll_capture_series 的步长比例、滑动耗时、稳定等待与重叠防漏检测。</p>
      <label class="field">
        <div>翻页步长比例 (step_ratio)<span class="hint">范围 0.15 .. 0.75</span></div>
        <input id="sc_step_ratio" type="number" min="0.15" max="0.75" step="0.02">
      </label>
      <label class="field">
        <div>滑动耗时 (duration_ms)<span class="hint">范围 150 .. 1500</span></div>
        <input id="sc_duration_ms" type="number" min="150" max="1500" step="10">
      </label>
      <label class="field">
        <div>翻页后静置 (settle_sec)<span class="hint">范围 0.2 .. 3.0 秒</span></div>
        <input id="sc_settle_sec" type="number" min="0.2" max="3.0" step="0.05">
      </label>
      <label class="field">
        <div>最小重叠阈值 (min_overlap_ratio)<span class="hint">范围 0.02 .. 0.40</span></div>
        <input id="sc_min_overlap_ratio" type="number" min="0.02" max="0.40" step="0.01">
      </label>
      <label class="field">
        <div>最大抓拍页数 (max_pages)<span class="hint">范围 1 .. 100</span></div>
        <input id="sc_max_pages" type="number" min="1" max="100" step="1">
      </label>
    </div>

    <div class="card">
      <h2>4. 监控台与局域网访问</h2>
      <p class="desc">设置监控页轮询间隔、默认操作标注显示，以及宿主机 LAN 监听时是否允许局域网查看。</p>
      <label class="field" id="lanRow">
        <div>开放局域网查看 (lan_enabled)<span class="hint">仅宿主机在 --host 0.0.0.0 时可切换</span></div>
        <input id="mon_lan_enabled" type="checkbox">
      </label>
      <label class="field">
        <div>页面刷新间隔 (refresh_ms)<span class="hint">范围 250 .. 5000 ms</span></div>
        <input id="mon_refresh_ms" type="number" min="250" max="5000" step="50">
      </label>
      <label class="field">
        <div>默认显示操作红框标注<span class="hint">打开监控页时的标注开关初始状态</span></div>
        <input id="mon_show_overlay_default" type="checkbox">
      </label>
    </div>

    <div class="card">
      <h2>5. 连接恢复、安全重连与超时保护</h2>
      <p class="desc">自动看门狗与确定性超时；开启目标校验后若无法确认投屏目标绝不盲点（「可以不做，不能做错」）。</p>
      <label class="field">
        <div>UxPlay 异常自动重启<span class="hint">AirPlay 接收进程退出时按退避拉起</span></div>
        <input id="rec_uxplay_auto_restart" type="checkbox">
      </label>
      <label class="field">
        <div>5分钟最大重启次数<span class="hint">范围 1 .. 20</span></div>
        <input id="rec_uxplay_max_restarts" type="number" min="1" max="20" step="1">
      </label>
      <label class="field">
        <div>画面停滞判定阈值 (秒)<span class="hint">范围 5 .. 120</span></div>
        <input id="rec_stale_frame_timeout_sec" type="number" min="5" max="120" step="1">
      </label>
      <label class="field">
        <div>单步超时上限 (秒)<span class="hint">范围 10 .. 300</span></div>
        <input id="rec_step_timeout_sec" type="number" min="10" max="300" step="5">
      </label>
      <label class="field">
        <div>单任务总超时上限 (秒)<span class="hint">范围 30 .. 3600</span></div>
        <input id="rec_task_timeout_sec" type="number" min="30" max="3600" step="10">
      </label>
      <label class="field">
        <div>断连弹窗等待上限 (秒)<span class="hint">范围 15 .. 900</span></div>
        <input id="rec_recovery_wait_timeout_sec" type="number" min="15" max="900" step="5">
      </label>
      <label class="field">
        <div>允许 BLE 自动重连镜像<span class="hint">断流时下拉控制中心打开镜像选择器</span></div>
        <input id="rec_auto_hid_reconnect_airplay" type="checkbox">
      </label>
      <label class="field">
        <div>严格校验投屏目标（不盲点）<span class="hint">无视觉/OCR确认目标时仅打开选择器拒绝盲点</span></div>
        <input id="rec_require_target_verification" type="checkbox">
      </label>
      <label class="field">
        <div>目标 AirPlay 设备名<span class="hint">如 XIAO-Phone-Agent</span></div>
        <input id="rec_airplay_target_name" type="text" maxlength="64">
      </label>
      <label class="field">
        <div>控制中心下拉起点 X<span class="hint">范围 0.50 .. 0.98</span></div>
        <input id="rec_cc_swipe_start_x" type="number" min="0.50" max="0.98" step="0.01">
      </label>
      <label class="field">
        <div>控制中心镜像按钮 X / Y<span class="hint">范围 X(0.05..0.95) / Y(0.10..0.90)</span></div>
        <div style="display:flex;gap:6px">
          <input id="rec_cc_mirror_x" type="number" min="0.05" max="0.95" step="0.01" style="width:68px">
          <input id="rec_cc_mirror_y" type="number" min="0.10" max="0.90" step="0.01" style="width:68px">
        </div>
      </label>
    </div>
  </div>

  <div class="card">
    <div class="actions">
      <button id="saveApplyBtn" class="ok" onclick="saveSettings(true)">保存并应用到开发板</button>
      <button id="refreshDeviceBtn" onclick="loadSettings(true)">从开发板读取</button>
      <button id="saveLocalBtn" onclick="saveSettings(false)">仅保存本机配置</button>
      <button id="resetBtn" class="danger" onclick="resetSettings()">恢复默认设置</button>
    </div>
  </div>
</div>

<script>
const $ = id => document.getElementById(id);
let isLocalhost = false;
let canServeLan = false;

function showBanner(msg, kind = 'ok') {
  const el = $('statusMsg');
  el.textContent = msg;
  el.className = 'banner show ' + kind;
}

function applyToForm(data) {
  const s = data.settings || {};
  const ka = s.keep_awake || {};
  const hid = s.hid || {};
  const sc = s.scroll_capture || {};
  const mon = s.monitor || {};
  const m = data.monitor || {};

  $('ka_enabled').checked = !!ka.enabled;
  $('ka_auto_on_session').checked = !!ka.auto_on_session;
  $('ka_interval_sec').value = ka.interval_sec ?? 18;
  $('ka_ttl_sec').value = ka.ttl_sec ?? 0;
  $('ka_jitter').value = ka.jitter ?? 48;

  $('hid_tap_wake_nudge').checked = !!hid.tap_wake_nudge;
  $('hid_tap_pre_delay_ms').value = hid.tap_pre_delay_ms ?? 80;
  $('hid_tap_hold_ms').value = hid.tap_hold_ms ?? 55;
  $('hid_swipe_hold_end_ms').value = hid.swipe_hold_end_ms ?? 120;

  $('sc_step_ratio').value = sc.step_ratio ?? 0.44;
  $('sc_duration_ms').value = sc.duration_ms ?? 520;
  $('sc_settle_sec').value = sc.settle_sec ?? 0.85;
  $('sc_min_overlap_ratio').value = sc.min_overlap_ratio ?? 0.08;
  $('sc_max_pages').value = sc.max_pages ?? 30;

  $('mon_refresh_ms').value = mon.refresh_ms ?? 700;
  $('mon_show_overlay_default').checked = !!mon.show_overlay_default;

  const rec = s.recovery || {};
  $('rec_uxplay_auto_restart').checked = rec.uxplay_auto_restart !== false;
  $('rec_uxplay_max_restarts').value = rec.uxplay_max_restarts ?? 5;
  $('rec_stale_frame_timeout_sec').value = rec.stale_frame_timeout_sec ?? 15;
  $('rec_step_timeout_sec').value = rec.step_timeout_sec ?? 45;
  $('rec_task_timeout_sec').value = rec.task_timeout_sec ?? 300;
  $('rec_recovery_wait_timeout_sec').value = rec.recovery_wait_timeout_sec ?? 120;
  $('rec_auto_hid_reconnect_airplay').checked = !!rec.auto_hid_reconnect_airplay;
  $('rec_require_target_verification').checked = rec.require_target_verification !== false;
  $('rec_airplay_target_name').value = rec.airplay_target_name ?? 'XIAO-Phone-Agent';
  $('rec_cc_swipe_start_x').value = rec.cc_swipe_start_x ?? 0.85;
  $('rec_cc_mirror_x').value = rec.cc_mirror_x ?? 0.38;
  $('rec_cc_mirror_y').value = rec.cc_mirror_y ?? 0.43;

  isLocalhost = !!m.is_localhost;
  canServeLan = !!m.can_serve_lan;
  $('lanRow').style.display = canServeLan ? 'flex' : 'none';
  $('mon_lan_enabled').checked = !!m.lan_enabled;

  $('hostBadge').textContent = isLocalhost ? '本机模式（可读写配置）' : '局域网只读模式';
  $('saveApplyBtn').disabled = !isLocalhost;
  $('saveLocalBtn').disabled = !isLocalhost;
  $('resetBtn').disabled = !isLocalhost;
  if (!isLocalhost) {
    showBanner('当前为局域网访问，仅本机（localhost）允许修改或同步平台设置。', 'warn');
  }
}

function collectPayload(applyToDevice) {
  const payload = {
    apply_to_device: !!applyToDevice,
    settings: {
      keep_awake: {
        enabled: $('ka_enabled').checked,
        auto_on_session: $('ka_auto_on_session').checked,
        interval_sec: Number($('ka_interval_sec').value),
        ttl_sec: Number($('ka_ttl_sec').value),
        jitter: Number($('ka_jitter').value),
      },
      hid: {
        tap_wake_nudge: $('hid_tap_wake_nudge').checked,
        tap_pre_delay_ms: Number($('hid_tap_pre_delay_ms').value),
        tap_hold_ms: Number($('hid_tap_hold_ms').value),
        swipe_hold_end_ms: Number($('hid_swipe_hold_end_ms').value),
      },
      scroll_capture: {
        step_ratio: Number($('sc_step_ratio').value),
        duration_ms: Number($('sc_duration_ms').value),
        settle_sec: Number($('sc_settle_sec').value),
        min_overlap_ratio: Number($('sc_min_overlap_ratio').value),
        max_pages: Number($('sc_max_pages').value),
      },
      monitor: {
        refresh_ms: Number($('mon_refresh_ms').value),
        show_overlay_default: $('mon_show_overlay_default').checked,
      },
      recovery: {
        uxplay_auto_restart: $('rec_uxplay_auto_restart').checked,
        uxplay_max_restarts: Number($('rec_uxplay_max_restarts').value),
        stale_frame_timeout_sec: Number($('rec_stale_frame_timeout_sec').value),
        step_timeout_sec: Number($('rec_step_timeout_sec').value),
        task_timeout_sec: Number($('rec_task_timeout_sec').value),
        recovery_wait_timeout_sec: Number($('rec_recovery_wait_timeout_sec').value),
        auto_hid_reconnect_airplay: $('rec_auto_hid_reconnect_airplay').checked,
        require_target_verification: $('rec_require_target_verification').checked,
        airplay_target_name: $('rec_airplay_target_name').value,
        cc_swipe_start_x: Number($('rec_cc_swipe_start_x').value),
        cc_mirror_x: Number($('rec_cc_mirror_x').value),
        cc_mirror_y: Number($('rec_cc_mirror_y').value),
      },
    },
  };
  if (canServeLan) {
    payload.lan_enabled = $('mon_lan_enabled').checked;
  }
  return payload;
}

async function loadSettings(manual = false) {
  try {
    const r = await fetch('/api/settings?refresh_device=1');
    const d = await r.json();
    if (!r.ok || !d.ok) {
      showBanner('加载设置失败：' + (d.error || r.status), 'err');
      return;
    }
    applyToForm(d);
    const sync = d.device_sync || (d.monitor && d.monitor.device_sync) || null;
    if (sync && sync.ok === false) {
      showBanner('开发板当前未连接或读取失败，表单显示的是本机缓存配置（未同步芯片）。', 'warn');
    } else if (manual && sync && sync.ok) {
      showBanner('已从 XIAO 开发板同步最新 NVS 配置。', 'ok');
    }
  } catch (e) {
    showBanner('加载设置失败：' + e, 'err');
  }
}

async function saveSettings(applyToDevice) {
  try {
    const r = await fetch('/api/settings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(collectPayload(applyToDevice)),
    });
    const d = await r.json();
    if (!r.ok || !d.ok) {
      showBanner('保存失败：' + (d.message || d.error || r.status), 'err');
      return;
    }
    applyToForm(d);
    if (applyToDevice) {
      const sync = d.device_sync || {};
      if (sync.ok) {
        showBanner('本机配置已保存，并已成功同步到 XIAO 开发板。', 'ok');
      } else {
        showBanner('本机配置已保存，但开发板未连接或同步失败（离线不影响保存）。', 'warn');
      }
    } else {
      showBanner('本机配置已保存。', 'ok');
    }
  } catch (e) {
    showBanner('保存失败：' + e, 'err');
  }
}

async function resetSettings() {
  try {
    const r = await fetch('/api/settings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ reset: true, apply_to_device: true }),
    });
    const d = await r.json();
    if (!r.ok || !d.ok) {
      showBanner('恢复默认失败：' + (d.message || d.error || r.status), 'err');
      return;
    }
    applyToForm(d);
    const sync = d.device_sync || {};
    if (sync.ok) {
      showBanner('已恢复默认设置并同步至 XIAO 开发板。', 'ok');
    } else {
      showBanner('已恢复本机默认设置，但开发板未连接或同步失败（未同步芯片）。', 'warn');
    }
  } catch (e) {
    showBanner('恢复默认失败：' + e, 'err');
  }
}

loadSettings();
</script>
</body>
</html>
"""

CLIPBOARD_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>XIAO Phone Agent — 共享文本剪贴板</title>
<style>
  :root {
    --bg: #0b1120; --card: #111827; --border: #1e293b; --text: #f8fafc;
    --muted: #94a3b8; --accent: #38bdf8; --ok: #22c55e; --warn: #f59e0b; --err: #ef4444;
  }
  * { box-sizing: border-box; }
  body { margin: 0; padding: 16px; background: var(--bg); color: var(--text); font-family: system-ui,-apple-system,sans-serif; }
  .wrap { max-width: 960px; margin: 0 auto; display: grid; gap: 14px; }
  .header { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; }
  .header h1 { margin: 0; font-size: 1.15rem; color: var(--accent); }
  .nav { display: flex; gap: 6px; align-items: center; flex-wrap: wrap; }
  .nav a { text-decoration: none; font-size: .82rem; padding: 5px 11px; border-radius: 8px; border: 1px solid var(--border); color: var(--muted); background: #0f172a; }
  .nav a.active { color: var(--text); border-color: var(--accent); background: #0ea5e922; }
  .toolbar { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
  .pill { font-size: .78rem; padding: 4px 10px; border-radius: 999px; background: #0f172a; border: 1px solid var(--border); color: var(--muted); }
  .pill.ok { color: var(--ok); border-color: #16a34a66; }
  .pill.warn { color: var(--warn); border-color: #f59e0b66; }
  .pill.err { color: var(--err); border-color: #dc262666; }
  button { background: #1d4ed8; color: #fff; border: 1px solid #3b82f6; border-radius: 8px; padding: 7px 13px; cursor: pointer; font: inherit; font-size: .85rem; }
  button.ok { background: #15803d; border-color: #22c55e; font-weight: 600; }
  button.sec { background: #1e293b; border-color: #334155; }
  button.danger { background: #991b1b; border-color: #dc2626; }
  .tip { padding: 10px 12px; border-radius: 10px; background: #0f172a; border: 1px solid var(--border); font-size: .82rem; color: var(--muted); line-height: 1.55; }
  .slots { display: grid; gap: 10px; }
  .slot-card { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 12px; display: grid; gap: 8px; }
  .slot-card.dirty { border-color: #f59e0b; }
  .slot-card.active-push { border-color: var(--accent); box-shadow: 0 0 0 1px rgba(56,189,248,0.28); }
  .slot-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; }
  .slot-title { font-weight: 600; font-size: .92rem; color: var(--accent); }
  .slot-meta { font-size: .75rem; color: var(--muted); }
  .slot-btns { display: flex; gap: 6px; flex-wrap: wrap; }
  .slot-btns button { padding: 6px 12px; font-size: .82rem; }
  button.push-btn { background: #0284c7; border-color: #38bdf8; font-weight: 600; }
  .toolbar input[type="text"] { background: #020617; color: var(--text); border: 1px solid #334155; border-radius: 8px; padding: 6px 10px; font: inherit; font-size: .84rem; width: 150px; }
  textarea { width: 100%; min-height: 82px; padding: 9px 10px; border-radius: 8px; border: 1px solid #334155; background: #020617; color: var(--text); font: inherit; font-size: .9rem; line-height: 1.45; resize: vertical; }
  textarea:focus { outline: none; border-color: var(--accent); }
  @media (max-width: 600px) {
    body { padding: 10px; }
    .slot-btns { width: 100%; }
    .slot-btns button { flex: 1; }
  }
</style>
</head>
<body>
<div class="wrap">
  <div class="header">
    <div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap">
      <h1>XIAO Phone Agent — 共享文本剪贴板</h1>
      <nav class="nav">
        <a href="/">实时监控与审计</a>
        <a href="/clipboard" class="active">共享剪贴板</a>
        <a href="/settings">平台设置</a>
      </nav>
    </div>
    <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
      <span id="activeSlotBadge" class="pill">当前推送槽位：#1</span>
      <span id="clipStatus" class="pill">就绪</span>
    </div>
  </div>

  <div class="tip">
    默认约定：<b>槽位 1 = PC → 手机</b>，<b>槽位 2 = 手机 → PC</b>（均可显式指定 1..10 任意槽位）。不监听系统剪贴板、不自动清空槽位；在本页或通过 <code>phone_clipboard_push</code> 点击 <b>「推送到手机」</b> 时，仅触发快捷指令（如 <code>ClipPull</code>）读取 <code>GET /api/slots/active/raw</code> 写入手机系统剪贴板，不自动粘贴。
  </div>

  <div class="toolbar">
    <button class="sec" onclick="loadSlots(true)">立即刷新</button>
    <button id="autoBtn" class="sec" onclick="toggleAutoRefresh()">自动刷新：开 (3s)</button>
    <button onclick="saveAllSlots()">一键保存全部</button>
    <button class="danger" onclick="clearAllSlots()">一键清空</button>
    <label style="display:inline-flex;align-items:center;gap:6px;font-size:.82rem;color:var(--muted)">
      推送指令名
      <input id="pushShortcutInput" type="text" value="ClipPull" placeholder="ClipPull">
    </label>
  </div>

  <div id="slotList" class="slots"></div>
</div>

<script>
const $ = id => document.getElementById(id);
const MAX_SLOTS = 10;
let autoRefresh = true;
let autoTimer = null;
const dirtySet = new Set();

function setClipStatus(msg, cls) {
  const el = $('clipStatus');
  el.textContent = msg;
  el.className = 'pill ' + (cls || '');
}

async function copyTextCompat(text) {
  if (navigator.clipboard && window.isSecureContext) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const ta = document.createElement('textarea');
  ta.value = text;
  ta.setAttribute('readonly', '');
  ta.style.position = 'fixed';
  ta.style.top = '-1000px';
  ta.style.left = '-1000px';
  ta.style.opacity = '0';
  document.body.appendChild(ta);
  ta.focus();
  ta.select();
  try {
    ta.setSelectionRange(0, text.length);
  } catch (_) {}
  const ok = document.execCommand('copy');
  document.body.removeChild(ta);
  if (!ok) throw new Error('浏览器未允许复制，请长按输入框全选复制');
}

function buildRows() {
  const list = $('slotList');
  list.innerHTML = '';
  for (let i = 1; i <= MAX_SLOTS; i++) {
    const card = document.createElement('div');
    card.className = 'slot-card';
    card.id = 'card_' + i;
    card.innerHTML = `
      <div class="slot-head">
        <div>
          <span class="slot-title">槽位 ${i}</span>
          <span id="badge_${i}" class="pill" style="display:none;margin-left:6px;padding:2px 8px;font-size:.72rem">当前推送</span>
          <span id="meta_${i}" class="slot-meta"> · 0 字</span>
        </div>
        <div class="slot-btns">
          <button class="push-btn" onclick="pushSlot(${i})">推送到手机</button>
          <button class="ok" onclick="copySlot(${i})">复制</button>
          <button onclick="saveSlot(${i})">保存</button>
          <button class="danger" onclick="clearSlot(${i})">清空</button>
        </div>
      </div>
      <textarea id="ta_${i}" placeholder="槽位 ${i}（支持大段中文、多行文本、代码块、链接…）"></textarea>
    `;
    const ta = card.querySelector('textarea');
    ta.addEventListener('input', () => {
      dirtySet.add(i);
      card.classList.add('dirty');
      updateMeta(i, ta.value.length, null);
    });
    list.appendChild(card);
  }
}

function updateMeta(id, len, updatedAt) {
  const el = $('meta_' + id);
  if (!el) return;
  const ts = updatedAt ? (' · ' + updatedAt.replace('T', ' ').slice(0, 19)) : '';
  el.textContent = ` · ${len} 字${ts}`;
}

function updateActivePushSlotUI(activeId) {
  const sid = Number(activeId) || 1;
  const badge = $('activeSlotBadge');
  if (badge) badge.textContent = '当前推送槽位：#' + sid;
  for (let i = 1; i <= MAX_SLOTS; i++) {
    const card = $('card_' + i);
    const sb = $('badge_' + i);
    const isAct = i === sid;
    if (card) card.classList.toggle('active-push', isAct);
    if (sb) sb.style.display = isAct ? 'inline-block' : 'none';
  }
}

async function loadSlots(force = false) {
  try {
    const r = await fetch('/api/slots');
    if (!r.ok) {
      setClipStatus('读取失败：HTTP ' + r.status, 'err');
      return;
    }
    const d = await r.json();
    if (d.active_push_slot) updateActivePushSlotUI(d.active_push_slot);
    const slots = d.slots || [];
    for (const s of slots) {
      const id = s.id;
      const ta = $('ta_' + id);
      if (!ta) continue;
      const isFocused = document.activeElement === ta;
      if (force || (!dirtySet.has(id) && !isFocused)) {
        ta.value = s.content || '';
        dirtySet.delete(id);
        $('card_' + id).classList.remove('dirty');
        updateMeta(id, ta.value.length, s.updated_at);
      }
    }
    setClipStatus('已同步 (' + new Date().toTimeString().slice(0, 8) + ')', 'ok');
  } catch (e) {
    setClipStatus('网络错误：' + e, 'err');
  }
}

async function copySlot(id) {
  const ta = $('ta_' + id);
  const text = ta ? ta.value : '';
  if (!text) {
    setClipStatus(`槽位 ${id} 为空`, 'warn');
    return;
  }
  try {
    await copyTextCompat(text);
    setClipStatus(`已复制槽位 ${id}（${text.length} 字）`, 'ok');
  } catch (e) {
    setClipStatus('复制失败：' + e.message, 'err');
  }
}

async function pushSlot(id) {
  const ta = $('ta_' + id);
  const content = ta ? ta.value : '';
  if (!content) {
    setClipStatus(`槽位 ${id} 为空，请先输入内容`, 'warn');
    return;
  }
  const shortcutEl = $('pushShortcutInput');
  const shortcut = (shortcutEl && shortcutEl.value.trim()) || 'ClipPull';
  try { localStorage.setItem('xiao_push_shortcut', shortcut); } catch (_) {}
  setClipStatus(`正在推送槽位 ${id} 到手机…`, 'warn');
  try {
    const r = await fetch('/api/clipboard/push', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ slot: id, content, shortcut }),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok || !d.ok) {
      setClipStatus('推送失败：' + (d.message || d.error || r.status), 'err');
      return;
    }
    dirtySet.delete(id);
    $('card_' + id).classList.remove('dirty');
    if (d.slot_data) updateMeta(id, (d.slot_data.content || '').length, d.slot_data.updated_at);
    updateActivePushSlotUI(d.active_push_slot || id);
    setClipStatus(`已推送槽位 ${id}（${d.length} 字 → ${d.shortcut}）`, 'ok');
  } catch (e) {
    setClipStatus('推送网络错误：' + e, 'err');
  }
}

async function saveSlot(id) {
  const ta = $('ta_' + id);
  const content = ta ? ta.value : '';
  const r = await fetch('/api/slots/' + id, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ content }),
  });
  const d = await r.json().catch(() => ({}));
  if (!r.ok || !d.ok) {
    setClipStatus('保存失败：' + (d.error || r.status), 'err');
    return;
  }
  dirtySet.delete(id);
  $('card_' + id).classList.remove('dirty');
  updateMeta(id, (d.slot.content || '').length, d.slot.updated_at);
  setClipStatus(`已保存槽位 ${id}`, 'ok');
}

async function clearSlot(id) {
  const r = await fetch('/api/slots/' + id, { method: 'DELETE' });
  const d = await r.json().catch(() => ({}));
  if (!r.ok || !d.ok) {
    setClipStatus('清空失败：' + (d.error || r.status), 'err');
    return;
  }
  dirtySet.delete(id);
  $('card_' + id).classList.remove('dirty');
  $('ta_' + id).value = '';
  updateMeta(id, 0, d.slot && d.slot.updated_at);
  setClipStatus(`已清空槽位 ${id}`, 'ok');
}

async function saveAllSlots() {
  const slots = [];
  for (let i = 1; i <= MAX_SLOTS; i++) {
    slots.push($('ta_' + i).value);
  }
  const r = await fetch('/api/slots', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ slots }),
  });
  const d = await r.json().catch(() => ({}));
  if (!r.ok || !d.ok) {
    setClipStatus('批量保存失败：' + (d.error || r.status), 'err');
    return;
  }
  dirtySet.clear();
  for (let i = 1; i <= MAX_SLOTS; i++) {
    $('card_' + i).classList.remove('dirty');
  }
  await loadSlots(true);
  setClipStatus('全部槽位已保存', 'ok');
}

async function clearAllSlots() {
  const r = await fetch('/api/slots', { method: 'DELETE' });
  const d = await r.json().catch(() => ({}));
  if (!r.ok || !d.ok) {
    setClipStatus('清空失败：' + (d.error || r.status), 'err');
    return;
  }
  dirtySet.clear();
  await loadSlots(true);
  setClipStatus('已清空全部槽位', 'ok');
}

function toggleAutoRefresh() {
  autoRefresh = !autoRefresh;
  $('autoBtn').textContent = autoRefresh ? '自动刷新：开 (3s)' : '自动刷新：关';
}

buildRows();
try {
  const savedShortcut = localStorage.getItem('xiao_push_shortcut');
  if (savedShortcut && $('pushShortcutInput')) $('pushShortcutInput').value = savedShortcut;
} catch (_) {}
loadSlots(true);
autoTimer = setInterval(() => {
  if (autoRefresh) loadSlots(false);
}, 3000);
</script>
</body>
</html>
"""


def _default_apply_device(payload: dict[str, Any]) -> dict[str, Any]:
    """Best-effort sync of keep_awake and hid defaults to XIAO hardware via XiaoTransport."""
    try:
        from mcp_server.transport import XiaoTransport

        transport = XiaoTransport()
        mode = str(payload.get("mode") or "all")
        settings = payload.get("settings") or {}
        ka = settings.get("keep_awake") or {}
        hid = settings.get("hid") or {}
        out: dict[str, Any] = {"ok": True}

        if mode in ("all", "keep_awake") and ka:
            ka_res = transport.request(
                "keep_awake",
                timeout=4.0,
                enabled=bool(ka.get("enabled", False)),
                mode=str(ka.get("mode", "key_ctrl")),
                interval_sec=int(ka.get("interval_sec", 18)),
                ttl_sec=int(ka.get("ttl_sec", 0)),
                jitter=int(ka.get("jitter", 48)),
                persist=bool(payload.get("persist", True)),
            )
            out["keep_awake"] = ka_res
            if not ka_res.get("ok"):
                out["ok"] = False

        if mode in ("all", "hid") and hid:
            hid_res = transport.request(
                "hid_config_set",
                timeout=4.0,
                tap_wake_nudge=bool(hid.get("tap_wake_nudge", True)),
                tap_pre_delay_ms=int(hid.get("tap_pre_delay_ms", 80)),
                tap_hold_ms=int(hid.get("tap_hold_ms", 55)),
                swipe_hold_end_ms=int(hid.get("swipe_hold_end_ms", 120)),
            )
            out["hid"] = hid_res
            if not hid_res.get("ok"):
                out["ok"] = False

        return out
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def _default_read_device() -> dict[str, Any]:
    """Best-effort read of live NVS keep_awake and HID defaults from XIAO hardware."""
    try:
        from mcp_server.transport import XiaoTransport

        return XiaoTransport().request("ble_status", timeout=3.0)
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def _default_safe_reconnect(payload: dict[str, Any]) -> dict[str, Any]:
    """Run attempt_safe_airplay_reconnect over XiaoTransport."""
    try:
        from mcp_server.transport import XiaoTransport

        rec_cfg = dict(payload.get("recovery") or {})
        rec_cfg["auto_hid_reconnect_airplay"] = True
        live_dir = Path(str(payload.get("live_dir")))
        res = attempt_safe_airplay_reconnect(
            XiaoTransport(),
            live_dir,
            rec_cfg,
            open_picker_even_if_blind=True,
        )
        return res.to_dict()
    except Exception as exc:
        return {"ok": False, "stage": "exception", "reason": str(exc), "action_taken": "none"}


def _clamp_unit(value: Any, default: float = 0.5) -> float:
    raw = default if value is None else float(value)
    return round(max(0.0, min(1.0, raw)), 4)


def _clamp_int(value: Any, lo: int, hi: int, default: int) -> int:
    raw = default if value is None else int(value)
    return max(lo, min(hi, raw))


ALLOWED_REMOTE_MODS = ("CTRL", "SHIFT", "ALT", "CMD", "GUI", "WIN")


def _normalize_remote_hid(
    body: dict[str, Any], hid_cfg: dict[str, Any]
) -> tuple[str, dict[str, Any]]:
    """Validate and normalize a Web remote-control HID request into (cmd, params)."""
    action = str(body.get("action") or "").strip().lower()
    if action == "tap":
        btn = "right" if str(body.get("button") or "").strip().lower() == "right" else "left"
        return (
            "tap",
            {
                "x": _clamp_unit(body.get("x")),
                "y": _clamp_unit(body.get("y")),
                "button": btn,
                "count": _clamp_int(body.get("count"), 1, 2, 1),
                "wake_nudge": bool(
                    hid_cfg.get("tap_wake_nudge", True)
                    if body.get("wake_nudge") is None
                    else body.get("wake_nudge")
                ),
                "pre_delay_ms": _clamp_int(
                    body.get("pre_delay_ms"),
                    0,
                    500,
                    int(hid_cfg.get("tap_pre_delay_ms", 80)),
                ),
                "hold_ms": _clamp_int(
                    body.get("hold_ms"),
                    20,
                    500,
                    int(hid_cfg.get("tap_hold_ms", 55)),
                ),
            },
        )
    if action == "long_press":
        return (
            "long_press",
            {
                "x": _clamp_unit(body.get("x")),
                "y": _clamp_unit(body.get("y")),
                "ms": _clamp_int(body.get("ms"), 200, 3000, 650),
                "button": "left",
            },
        )
    if action == "swipe":
        return (
            "swipe",
            {
                "x1": _clamp_unit(body.get("x1")),
                "y1": _clamp_unit(body.get("y1")),
                "x2": _clamp_unit(body.get("x2")),
                "y2": _clamp_unit(body.get("y2")),
                "duration_ms": _clamp_int(body.get("duration_ms"), 80, 3000, 320),
                "button": "left",
                "hold_end_ms": _clamp_int(
                    body.get("hold_end_ms"),
                    0,
                    1000,
                    int(hid_cfg.get("swipe_hold_end_ms", 120)),
                ),
            },
        )
    if action == "mouse_goto":
        return (
            "mouse_goto",
            {
                "x": _clamp_unit(body.get("x")),
                "y": _clamp_unit(body.get("y")),
            },
        )
    if action == "key_tap":
        raw_key = body.get("key")
        if not isinstance(raw_key, str):
            raise ValueError("missing_key")
        key = "SPACE" if raw_key == " " else raw_key.strip()
        if not key or len(key) > 16 or any(ord(ch) < 32 or ord(ch) > 126 for ch in key):
            raise ValueError("missing_key")
        mods_in = body.get("mods") or []
        mods: list[str] = []
        if isinstance(mods_in, list):
            for item in mods_in:
                m = str(item or "").strip().upper()
                if m in ALLOWED_REMOTE_MODS and m not in mods:
                    mods.append(m)
        params: dict[str, Any] = {"key": key}
        if mods:
            params["mods"] = mods
        return ("key_tap", params)
    if action == "key_text":
        raw_text = body.get("text")
        if not isinstance(raw_text, str) or not raw_text:
            raise ValueError("missing_text")
        if len(raw_text) > 256:
            raise ValueError("text_too_long")
        return ("key_text", {"text": raw_text})
    raise ValueError("unsupported_action")


class _MonitorHidBridge:
    """Serialized, auto-closing HID bridge for low-latency Web remote control."""

    def __init__(
        self,
        idle_close_sec: float = 2.0,
        client_factory: Callable[[], Any] | None = None,
    ) -> None:
        self.idle_close_sec = float(idle_close_sec)
        self._client_factory = client_factory
        self._lock = threading.Lock()
        self._client: Any = None
        self._idle_timer: threading.Timer | None = None

    def _cancel_timer_locked(self) -> None:
        if self._idle_timer is not None:
            self._idle_timer.cancel()
            self._idle_timer = None

    def _close_client_locked(self) -> None:
        self._cancel_timer_locked()
        if self._client is not None:
            try:
                self._client.close()
            except Exception:
                pass
            self._client = None

    def _schedule_idle_close_locked(self) -> None:
        self._cancel_timer_locked()
        if self.idle_close_sec > 0:
            timer = threading.Timer(self.idle_close_sec, self.release)
            timer.daemon = True
            timer.start()
            self._idle_timer = timer

    def _ensure_client_locked(self) -> Any:
        if self._client is not None:
            ser = getattr(self._client, "_ser", None)
            if ser is None or getattr(ser, "is_open", True):
                return self._client
            self._close_client_locked()

        if self._client_factory is not None:
            cli = self._client_factory()
        else:
            from host.xiao_client import XiaoClient

            port = os.environ.get("XIAO_PORT") or None
            cli = XiaoClient(port=port, timeout=6.0)
        if hasattr(cli, "open"):
            cli.open()
        ser = getattr(cli, "_ser", None)
        if ser is not None and hasattr(ser, "write"):
            ser.write(b"\n")
            ser.flush()
            time.sleep(0.05)
            ser.reset_input_buffer()
        self._client = cli
        return cli

    def execute(self, cmd: str, **params: Any) -> dict[str, Any]:
        raw_timeout = params.pop("timeout", 6.0)
        try:
            req_timeout = float(raw_timeout) if raw_timeout is not None else 6.0
        except (TypeError, ValueError):
            req_timeout = 6.0
        mode = os.environ.get("XIAO_TRANSPORT", "serial").strip().lower()
        with self._lock:
            if self._client_factory is None and mode in ("http", "ble"):
                try:
                    from mcp_server.transport import XiaoTransport

                    return XiaoTransport(mode=mode).request(cmd, timeout=req_timeout, **params)
                except Exception as exc:
                    return {"ok": False, "error": str(exc), "transport": mode}

            last_exc: Exception | None = None
            for _attempt in range(2):
                try:
                    cli = self._ensure_client_locked()
                    res = cli.request(cmd, timeout=req_timeout, **params)
                    self._schedule_idle_close_locked()
                    return res if isinstance(res, dict) else {"ok": bool(res)}
                except Exception as exc:
                    last_exc = exc
                    self._close_client_locked()
            return {"ok": False, "error": str(last_exc or "serial_error")}

    def release(self) -> None:
        with self._lock:
            self._close_client_locked()


class _MonitorState:
    def __init__(
        self,
        live_dir: Path | None,
        log_dir: Path | None,
        token: str = "",
        bind_host: str = "127.0.0.1",
        lan_enabled: bool | None = None,
        settings_path: Path | str | None = None,
        clipboard_path: Path | str | None = None,
        apply_device_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        read_device_fn: Callable[[], dict[str, Any]] | None = None,
        health_provider: Callable[[], dict[str, Any]] | None = None,
        reconnect_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        hid_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        bound_port: int = 8765,
        advertise_url: str = "",
        anchor_device_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self.live_dir = Path(live_dir) if live_dir is not None else default_live_dir()
        self.audit = AuditLogger(log_dir=log_dir)
        self.intervention_store = InterventionStore(log_dir=self.audit.sessions_dir.parent)
        resolved_settings = settings_path
        if (
            resolved_settings is None
            and log_dir is not None
            and not os.environ.get("XIAO_SETTINGS_PATH", "").strip()
        ):
            resolved_settings = Path(log_dir) / "platform_settings.json"
        self.settings_store = PlatformSettingsStore(settings_path=resolved_settings)
        resolved_clipboard = clipboard_path
        if (
            resolved_clipboard is None
            and log_dir is not None
            and not os.environ.get("XIAO_CLIPBOARD_PATH", "").strip()
        ):
            resolved_clipboard = Path(log_dir) / "clipboard_slots.json"
        self.clipboard_store = ClipboardStore(clipboard_path=resolved_clipboard)
        self.apply_device_fn = apply_device_fn
        self.read_device_fn = read_device_fn
        self.health_provider = health_provider
        self.reconnect_fn = reconnect_fn
        self.hid_fn = hid_fn
        self._hid_bridge = _MonitorHidBridge(idle_close_sec=2.0)
        self.token = (token or "").strip()
        self.bind_host = bind_host
        self.bound_port = int(bound_port)
        self.advertise_url = (advertise_url or "").strip()
        self.anchor_device_fn = anchor_device_fn
        self._last_anchor_sync: dict[str, Any] | None = None
        self._last_device_sync: dict[str, Any] | None = None
        self.can_serve_lan = not is_loopback_address(bind_host)
        self._lan_enabled = self.can_serve_lan if lan_enabled is None else bool(lan_enabled)

    def build_health(self) -> dict[str, Any]:
        settings = self.settings_store.get()
        rec_cfg = settings.get("recovery", {})
        stale_thresh = int(rec_cfg.get("stale_frame_timeout_sec", 15))
        frame_path, age_sec = find_latest_live_frame(live_dir=self.live_dir)
        if frame_path is None and age_sec is None:
            airplay_status = "no_frames"
        elif age_sec is not None and age_sec <= stale_thresh:
            airplay_status = "live"
        else:
            airplay_status = "stale"
        sup = self.health_provider() if self.health_provider is not None else {}
        return {
            "airplay": {
                "status": airplay_status,
                "frame_age_sec": age_sec,
                "stale_threshold_sec": stale_thresh,
                "supervisor": sup,
            },
            "intervention": self.intervention_store.get_active(),
            "recovery_settings": rec_cfg,
        }

    def trigger_safe_reconnect(self) -> dict[str, Any]:
        settings = self.settings_store.get()
        payload = {"recovery": settings.get("recovery", {}), "live_dir": str(self.live_dir)}
        fn = self.reconnect_fn or _default_safe_reconnect
        try:
            res = fn(payload)
            return res if isinstance(res, dict) else {"ok": bool(res)}
        except Exception as exc:
            return {"ok": False, "stage": "exception", "reason": str(exc), "action_taken": "none"}

    def is_lan_enabled(self) -> bool:
        with self._lock:
            return self._lan_enabled

    def set_lan_enabled(self, enabled: bool) -> bool:
        with self._lock:
            self._lan_enabled = bool(enabled)
            return self._lan_enabled

    def get_device_sync_status(self) -> dict[str, Any] | None:
        with self._lock:
            return dict(self._last_device_sync) if self._last_device_sync is not None else None

    def sync_from_device(self) -> dict[str, Any]:
        fn = self.read_device_fn or _default_read_device
        try:
            resp = fn()
        except Exception as exc:
            sync_info: dict[str, Any] = {
                "ok": False,
                "in_sync": False,
                "source": "device_pull",
                "synced_at": time.time(),
                "error": str(exc),
            }
            with self._lock:
                self._last_device_sync = dict(sync_info)
            return sync_info

        if not isinstance(resp, dict) or not resp.get("ok"):
            err = resp.get("error") if isinstance(resp, dict) else "invalid_device_response"
            sync_info = {
                "ok": False,
                "in_sync": False,
                "source": "device_pull",
                "synced_at": time.time(),
                "error": str(err or "device_read_failed"),
            }
            with self._lock:
                self._last_device_sync = dict(sync_info)
            return sync_info

        patch = extract_device_settings_patch(resp)
        if patch:
            self.settings_store.update(patch)
        sync_info = {
            "ok": True,
            "in_sync": True,
            "source": "device_pull",
            "synced_at": time.time(),
            "ble_connected": bool(resp.get("ble_connected", False)),
            "keep_awake_pulses": int(resp.get("keep_awake_pulses") or 0),
            "keep_awake_remaining_sec": int(resp.get("keep_awake_remaining_sec") or 0),
        }
        with self._lock:
            self._last_device_sync = dict(sync_info)
        return sync_info

    def sync_to_device(
        self,
        settings: dict[str, Any],
        mode: str = "all",
        persist: bool = True,
    ) -> dict[str, Any]:
        payload = {"mode": mode, "persist": persist, "settings": settings}
        fn = self.apply_device_fn or _default_apply_device
        try:
            raw_res = fn(payload)
            res = raw_res if isinstance(raw_res, dict) else {"ok": bool(raw_res)}
        except Exception as exc:
            res = {"ok": False, "error": str(exc)}

        if res.get("ok"):
            confirmed_patch: dict[str, dict[str, Any]] = {}
            for sub_key in ("keep_awake", "hid"):
                sub = res.get(sub_key)
                if isinstance(sub, dict) and sub.get("ok"):
                    confirmed_patch.update(extract_device_settings_patch(sub))
            if confirmed_patch:
                self.settings_store.update(confirmed_patch)
            sync_info: dict[str, Any] = {
                "ok": True,
                "in_sync": True,
                "source": "pc_push",
                "synced_at": time.time(),
            }
        else:
            sync_info = {
                "ok": False,
                "in_sync": False,
                "source": "pc_push",
                "synced_at": time.time(),
                "error": str(res.get("error") or "sync_failed"),
            }
        with self._lock:
            self._last_device_sync = dict(sync_info)
        return res

    def execute_remote_hid(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        hid_cfg = self.settings_store.get().get("hid", {})
        try:
            cmd, params = _normalize_remote_hid(body, hid_cfg)
        except (ValueError, TypeError) as exc:
            return (400, {"ok": False, "error": str(exc)})
        try:
            if self.hid_fn is not None:
                res = self.hid_fn({"cmd": cmd, **params})
                res_dict = res if isinstance(res, dict) else {"ok": bool(res)}
            else:
                res_dict = self._hid_bridge.execute(cmd, **params)
            return (200, {"ok": bool(res_dict.get("ok")), "action": cmd, "result": res_dict})
        except Exception as exc:
            return (500, {"ok": False, "action": cmd, "error": str(exc)})

    def release_remote_hid(self) -> None:
        self._hid_bridge.release()

    def get_last_anchor_sync(self) -> dict[str, Any] | None:
        with self._lock:
            return dict(self._last_anchor_sync) if self._last_anchor_sync is not None else None

    def sync_monitor_anchor(self, explicit_url: str = "", persist: bool = True) -> dict[str, Any]:
        target_url = (explicit_url or self.advertise_url or "").strip()
        res = report_monitor_url_to_device(
            monitor_url=target_url,
            port=self.bound_port,
            bind_host=self.bind_host,
            persist=bool(persist),
            device_fn=self.anchor_device_fn,
        )
        with self._lock:
            self._last_anchor_sync = dict(res)
        return dict(res)

    def push_clipboard_to_phone(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """Save optional content, set active_push_slot, and optionally trigger Spotlight pull (no Cmd+V, no clear)."""
        raw_slot = body.get("slot", DEFAULT_PUSH_SLOT)
        if raw_slot is None:
            raw_slot = DEFAULT_PUSH_SLOT
        if isinstance(raw_slot, bool):
            return (400, {"ok": False, "error": "invalid_slot_id"})
        try:
            sid = int(raw_slot)
        except (TypeError, ValueError):
            return (400, {"ok": False, "error": "invalid_slot_id"})
        if not (1 <= sid <= MAX_CLIPBOARD_SLOTS):
            return (400, {"ok": False, "error": "invalid_slot_id"})

        raw_content = body.get("content") if "content" in body else body.get("text")
        if raw_content is not None:
            slot_data = self.clipboard_store.set_slot(sid, str(raw_content))
        else:
            slot_data = self.clipboard_store.get_slot(sid)

        if not slot_data.get("content"):
            return (400, {"ok": False, "error": "slot_empty", "slot": sid})

        self.clipboard_store.set_active_push_slot(sid)

        default_shortcut = (
            os.environ.get("XIAO_CLIPBOARD_PULL_SHORTCUT", DEFAULT_CLIPBOARD_PULL_SHORTCUT).strip()
            or DEFAULT_CLIPBOARD_PULL_SHORTCUT
        )
        shortcut = str(body.get("shortcut") or default_shortcut).strip() or default_shortcut
        ime_commit = bool(body.get("ime_commit", True))
        trigger_hid = bool(body.get("trigger_hid", True))

        def _clamp_wait(key: str, fallback: float) -> float:
            val = body.get(key)
            if val is None or isinstance(val, bool):
                return fallback
            try:
                num = float(val)
            except (TypeError, ValueError):
                return fallback
            return max(0.0, min(5.0, num))

        spotlight_wait_sec = _clamp_wait("spotlight_wait_sec", 0.45)
        search_wait_sec = _clamp_wait("search_wait_sec", 0.45)
        ime_commit_wait_sec = _clamp_wait("ime_commit_wait_sec", 0.18)

        executed: list[dict[str, Any]] = []
        if trigger_hid:
            def _send(label: str, cmd: str, **params: Any) -> dict[str, Any]:
                if self.hid_fn is not None:
                    res = self.hid_fn({"cmd": cmd, **params})
                    res_dict = res if isinstance(res, dict) else {"ok": bool(res)}
                else:
                    res_dict = self._hid_bridge.execute(cmd, **params)
                executed.append({"step": label, "cmd": cmd, "ok": bool(res_dict.get("ok"))})
                return res_dict

            r_spot = _send("open_spotlight", "key_tap", key="SPACE", mods=["CMD"])
            if not r_spot.get("ok"):
                return (
                    200,
                    {
                        "ok": False,
                        "error": r_spot.get("error") or "spotlight_hotkey_failed",
                        "slot": sid,
                        "active_push_slot": sid,
                        "shortcut": shortcut,
                        "triggered_hid": True,
                        "steps": executed,
                    },
                )
            if spotlight_wait_sec > 0:
                time.sleep(spotlight_wait_sec)

            r_type = _send("type_query", "key_text", text=shortcut, timeout=25.0)
            if not r_type.get("ok"):
                return (
                    200,
                    {
                        "ok": False,
                        "error": r_type.get("error") or "spotlight_type_failed",
                        "slot": sid,
                        "active_push_slot": sid,
                        "shortcut": shortcut,
                        "triggered_hid": True,
                        "steps": executed,
                    },
                )
            if search_wait_sec > 0:
                time.sleep(search_wait_sec)

            r_enter1 = _send("enter_primary", "key_tap", key="ENTER")
            if not r_enter1.get("ok"):
                return (
                    200,
                    {
                        "ok": False,
                        "error": r_enter1.get("error") or "spotlight_enter_failed",
                        "slot": sid,
                        "active_push_slot": sid,
                        "shortcut": shortcut,
                        "triggered_hid": True,
                        "steps": executed,
                    },
                )
            if ime_commit:
                if ime_commit_wait_sec > 0:
                    time.sleep(ime_commit_wait_sec)
                r_enter2 = _send("enter_ime_commit", "key_tap", key="ENTER")
                if not r_enter2.get("ok"):
                    return (
                        200,
                        {
                            "ok": False,
                            "error": r_enter2.get("error") or "spotlight_ime_commit_failed",
                            "slot": sid,
                            "active_push_slot": sid,
                            "shortcut": shortcut,
                            "triggered_hid": True,
                            "steps": executed,
                        },
                    )

        return (
            200,
            {
                "ok": True,
                "slot": sid,
                "active_push_slot": sid,
                "length": len(slot_data["content"]),
                "truncated": bool(slot_data.get("truncated", False)),
                "shortcut": shortcut,
                "triggered_hid": trigger_hid,
                "steps": executed,
                "slot_data": slot_data,
            },
        )


def _make_handler(state: _MonitorState) -> type[BaseHTTPRequestHandler]:
    class MonitorHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_bytes(
            self,
            code: int,
            content_type: str,
            data: bytes,
            extra_headers: list[tuple[str, str]] | None = None,
        ) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            for k, v in extra_headers or ():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _send_json(
            self,
            code: int,
            payload: Any,
            extra_headers: list[tuple[str, str]] | None = None,
        ) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send_bytes(code, "application/json; charset=utf-8", raw, extra_headers=extra_headers)

        def _authorize(self, parsed: Any) -> tuple[bool, bool, bool]:
            """Return (authorized, matched_via_query, bad_query_token)."""
            client_ip = self.client_address[0] if self.client_address else ""
            if not state.token or is_loopback_address(client_ip):
                return True, False, False

            qs = parse_qs(parsed.query)
            query_token = (qs.get("token") or [""])[0].strip()
            if query_token and hmac.compare_digest(query_token, state.token):
                return True, True, False

            cookie_hdr = self.headers.get("Cookie", "")
            if cookie_hdr:
                cookie = SimpleCookie()
                try:
                    cookie.load(cookie_hdr)
                except Exception:
                    cookie = SimpleCookie()
                morsel = cookie.get(TOKEN_COOKIE_NAME)
                if morsel is not None and hmac.compare_digest(morsel.value, state.token):
                    return True, False, False

            hdr_token = (self.headers.get("X-Monitor-Token") or "").strip()
            if not hdr_token:
                auth_hdr = (self.headers.get("Authorization") or "").strip()
                if auth_hdr.lower().startswith("bearer "):
                    hdr_token = auth_hdr[7:].strip()
            if hdr_token and hmac.compare_digest(hdr_token, state.token):
                return True, False, False

            return False, False, bool(query_token)

        def _read_json_body(self, max_bytes: int = 32768) -> dict[str, Any] | None:
            raw_len = int(self.headers.get("Content-Length") or "0")
            if raw_len <= 0:
                return {}
            if raw_len > max_bytes:
                self._send_json(413, {"ok": False, "error": "payload_too_large"})
                return None
            try:
                parsed_body = json.loads(self.rfile.read(raw_len).decode("utf-8"))
                return parsed_body if isinstance(parsed_body, dict) else {}
            except Exception:
                self._send_json(400, {"ok": False, "error": "invalid_json"})
                return None

        @staticmethod
        def _parse_slot_route(path: str) -> tuple[str, int | None, bool]:
            """Parse /api/slots, /api/slots/active[/raw], or /api/slots/<id>[/raw]."""
            if path == "/api/slots":
                return ("collection", None, False)
            if not path.startswith("/api/slots/"):
                return ("none", None, False)
            parts = [p for p in path[len("/api/slots/") :].split("/") if p]
            if len(parts) == 1 and parts[0] == "active":
                return ("active", None, False)
            if len(parts) == 2 and parts[0] == "active" and parts[1] == "raw":
                return ("active", None, True)
            if len(parts) == 1:
                try:
                    return ("item", int(parts[0]), False)
                except ValueError:
                    return ("bad_id", None, False)
            if len(parts) == 2 and parts[1] == "raw":
                try:
                    return ("item", int(parts[0]), True)
                except ValueError:
                    return ("bad_id", None, True)
            return ("none", None, False)

        def _check_write_access(
            self, parsed: Any, *, allow_lan: bool
        ) -> tuple[bool, bool, list[tuple[str, str]]]:
            client_ip = self.client_address[0] if self.client_address else ""
            is_local = is_loopback_address(client_ip)
            if not is_local and not allow_lan:
                self._send_json(
                    403,
                    {
                        "ok": False,
                        "error": "localhost_only",
                        "message": "仅允许本机修改监控台开关或平台设置",
                    },
                )
                return False, is_local, []
            if allow_lan:
                if not is_local and not state.is_lan_enabled():
                    self._send_json(403, {"ok": False, "error": "lan_access_disabled"})
                    return False, is_local, []
                authorized, _, _ = self._authorize(parsed)
                if not authorized:
                    self._send_json(401, {"ok": False, "error": "unauthorized"})
                    return False, is_local, []
            return True, is_local, []

        def _handle_slots_write(self, method: str, path: str, body: dict[str, Any]) -> None:
            kind, slot_id, is_raw = self._parse_slot_route(path)
            if is_raw or kind == "none":
                self._send_json(404, {"ok": False, "error": "not_found"})
                return
            if kind == "bad_id":
                self._send_json(400, {"ok": False, "error": "invalid_slot_id"})
                return
            if method == "DELETE":
                try:
                    if kind == "active":
                        self._send_json(400, {"ok": False, "error": "cannot_delete_active_pointer"})
                        return
                    if kind == "collection":
                        slots = state.clipboard_store.clear_all()
                        self._send_json(200, {"ok": True, "slots": slots, "texts": [s["content"] for s in slots]})
                    else:
                        slot = state.clipboard_store.clear_slot(slot_id or 0)
                        self._send_json(200, {"ok": True, "slot": slot})
                except ValueError as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                return
            try:
                if kind == "active":
                    raw_sid = body.get("slot")
                    if raw_sid is None and "slot_id" in body:
                        raw_sid = body.get("slot_id")
                    if isinstance(raw_sid, bool):
                        raise ValueError("invalid_slot_id")
                    res_active = state.clipboard_store.set_active_push_slot(raw_sid)
                    self._send_json(200, {"ok": True, **res_active})
                    return
                if kind == "collection":
                    raw_slots = body.get("slots")
                    if not isinstance(raw_slots, list):
                        self._send_json(400, {"ok": False, "error": "invalid_slots_payload"})
                        return
                    slots = state.clipboard_store.set_all(raw_slots)
                    self._send_json(200, {"ok": True, "slots": slots, "texts": [s["content"] for s in slots]})
                else:
                    content = body.get("content")
                    if content is None and "text" in body:
                        content = body.get("text")
                    slot = state.clipboard_store.set_slot(slot_id or 0, "" if content is None else str(content))
                    self._send_json(200, {"ok": True, "slot": slot})
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})

        @staticmethod
        def _monitor_info(is_local: bool) -> dict[str, Any]:
            return {
                "is_localhost": is_local,
                "can_serve_lan": state.can_serve_lan,
                "lan_enabled": state.is_lan_enabled(),
                "token_configured": bool(state.token),
                "anchor_sync": state.get_last_anchor_sync(),
                "device_sync": state.get_device_sync_status(),
            }

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            client_ip = self.client_address[0] if self.client_address else ""
            is_local = is_loopback_address(client_ip)
            html_paths = ("/", "/index.html", "/settings", "/clipboard")

            if not is_local and not state.is_lan_enabled():
                if path in html_paths:
                    self._send_bytes(
                        403,
                        "text/html; charset=utf-8",
                        LAN_DISABLED_HTML.encode("utf-8"),
                    )
                    return
                self._send_json(
                    403,
                    {
                        "ok": False,
                        "error": "lan_access_disabled",
                        "message": "局域网访问未开放",
                    },
                )
                return

            authorized, from_query, bad_query = self._authorize(parsed)
            if not authorized:
                if path in html_paths:
                    err_html = '<div class="err">口令错误，请重试。</div>' if bad_query else ""
                    html = TOKEN_GATE_HTML.replace("__ERROR_BLOCK__", err_html)
                    self._send_bytes(401, "text/html; charset=utf-8", html.encode("utf-8"))
                    return
                self._send_json(401, {"ok": False, "error": "unauthorized"})
                return

            cookie_headers: list[tuple[str, str]] = []
            if from_query and state.token:
                cookie_val = f"{TOKEN_COOKIE_NAME}={state.token}; HttpOnly; SameSite=Lax; Path=/"
                cookie_headers.append(("Set-Cookie", cookie_val))
                if path in html_paths:
                    target_loc = path if path in ("/settings", "/clipboard") else "/"
                    self.send_response(302)
                    self.send_header("Location", target_loc)
                    self.send_header("Set-Cookie", cookie_val)
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return

            if path == "/" or path == "/index.html":
                self._send_bytes(
                    200,
                    "text/html; charset=utf-8",
                    MONITOR_HTML.encode("utf-8"),
                    extra_headers=cookie_headers,
                )
                return

            if path == "/settings":
                self._send_bytes(
                    200,
                    "text/html; charset=utf-8",
                    SETTINGS_HTML.encode("utf-8"),
                    extra_headers=cookie_headers,
                )
                return

            if path == "/clipboard":
                self._send_bytes(
                    200,
                    "text/html; charset=utf-8",
                    CLIPBOARD_HTML.encode("utf-8"),
                    extra_headers=cookie_headers,
                )
                return

            slot_kind, slot_id, slot_raw = self._parse_slot_route(path)
            if slot_kind != "none":
                if slot_kind == "bad_id":
                    self._send_json(400, {"ok": False, "error": "invalid_slot_id"}, extra_headers=cookie_headers)
                    return
                if slot_kind == "collection" and not slot_raw:
                    slots = state.clipboard_store.list_slots()
                    active_push_slot = state.clipboard_store.get_active_push_slot_id()
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "active_push_slot": active_push_slot,
                            "max_slots": MAX_CLIPBOARD_SLOTS,
                            "max_text_length": MAX_CLIPBOARD_TEXT_LEN,
                            "slots": slots,
                            "texts": [s["content"] for s in slots],
                        },
                        extra_headers=cookie_headers,
                    )
                    return
                if slot_kind == "active":
                    active_data = state.clipboard_store.get_active_slot()
                    if slot_raw:
                        self._send_bytes(
                            200,
                            "text/plain; charset=utf-8",
                            str(active_data["slot"]["content"]).encode("utf-8"),
                            extra_headers=cookie_headers,
                        )
                        return
                    self._send_json(200, {"ok": True, **active_data}, extra_headers=cookie_headers)
                    return
                if slot_kind == "item":
                    try:
                        slot = state.clipboard_store.get_slot(slot_id or 0)
                    except ValueError as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)}, extra_headers=cookie_headers)
                        return
                    if slot_raw:
                        self._send_bytes(
                            200,
                            "text/plain; charset=utf-8",
                            str(slot["content"]).encode("utf-8"),
                            extra_headers=cookie_headers,
                        )
                        return
                    self._send_json(200, {"ok": True, "slot": slot}, extra_headers=cookie_headers)
                    return

            if path == "/api/settings":
                qs = parse_qs(parsed.query)
                refresh_flag = (qs.get("refresh_device") or [""])[0].strip().lower()
                if refresh_flag in ("1", "true", "yes"):
                    state.sync_from_device()
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "settings": state.settings_store.get(),
                        "monitor": self._monitor_info(is_local),
                        "device_sync": state.get_device_sync_status(),
                    },
                    extra_headers=cookie_headers,
                )
                return

            if path == "/api/live.jpg":
                frame_path, _age = find_latest_live_frame(live_dir=state.live_dir)
                if frame_path is None or not frame_path.is_file():
                    self.send_response(204)
                    self.send_header("Cache-Control", "no-store")
                    for k, v in cookie_headers:
                        self.send_header(k, v)
                    self.end_headers()
                    return
                ctype = "image/png" if frame_path.suffix.lower() == ".png" else "image/jpeg"
                self._send_bytes(200, ctype, frame_path.read_bytes(), extra_headers=cookie_headers)
                return

            if path == "/api/health":
                health = state.build_health()
                self._send_json(
                    200,
                    {"ok": True, **health, "monitor": self._monitor_info(is_local)},
                    extra_headers=cookie_headers,
                )
                return

            if path == "/api/latest":
                frame_path, age_sec = find_latest_live_frame(live_dir=state.live_dir)
                latest_action = state.audit.get_latest_action()
                sessions = state.audit.list_sessions(limit=1)
                health = state.build_health()
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "live_frame": {
                            "dir": str(state.live_dir),
                            "available": frame_path is not None,
                            "age_sec": age_sec,
                        },
                        "airplay_health": health["airplay"],
                        "intervention": health["intervention"],
                        "monitor": self._monitor_info(is_local),
                        "settings": state.settings_store.get(),
                        "latest_action": latest_action,
                        "latest_session": sessions[0] if sessions else None,
                    },
                    extra_headers=cookie_headers,
                )
                return

            if path == "/api/sessions":
                self._send_json(
                    200,
                    {"ok": True, "sessions": state.audit.list_sessions(limit=25)},
                    extra_headers=cookie_headers,
                )
                return

            if path.startswith("/api/sessions/"):
                rel = path[len("/api/sessions/") :]
                parts = [p for p in rel.split("/") if p]
                if len(parts) == 1:
                    sid = parts[0]
                    if not SAFE_NAME_RE.match(sid) or ".." in sid:
                        self._send_json(400, {"ok": False, "error": "invalid_session_id"})
                        return
                    sess = state.audit.get_session(sid)
                    if not sess:
                        self._send_json(404, {"ok": False, "error": "session_not_found"})
                        return
                    self._send_json(200, sess, extra_headers=cookie_headers)
                    return

                if len(parts) == 3 and parts[1] == "frames":
                    sid, fname = parts[0], parts[2]
                    if (
                        not SAFE_NAME_RE.match(sid)
                        or not SAFE_NAME_RE.match(fname)
                        or ".." in sid
                        or ".." in fname
                    ):
                        self._send_json(400, {"ok": False, "error": "invalid_path"})
                        return
                    fpath = state.audit.sessions_dir / sid / "frames" / fname
                    if not fpath.is_file():
                        self._send_json(404, {"ok": False, "error": "frame_not_found"})
                        return
                    ctype = "image/png" if fpath.suffix.lower() == ".png" else "image/jpeg"
                    self._send_bytes(200, ctype, fpath.read_bytes(), extra_headers=cookie_headers)
                    return

            self._send_json(404, {"ok": False, "error": "not_found"})

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            slot_kind, _, slot_raw = self._parse_slot_route(path)
            is_slot_write = slot_kind in ("collection", "item", "active") and not slot_raw
            if not is_slot_write and path not in (
                "/api/lan_access",
                "/api/settings",
                "/api/keep_awake",
                "/api/intervention/decision",
                "/api/reconnect_airplay",
                "/api/remote/hid",
                "/api/remote/release",
                "/api/clipboard/push",
                "/api/monitor_url/sync",
            ):
                self._send_json(404, {"ok": False, "error": "not_found"})
                return

            allow_lan = is_slot_write or path in ("/api/intervention/decision", "/api/reconnect_airplay")
            ok_access, _, _ = self._check_write_access(parsed, allow_lan=allow_lan)
            if not ok_access:
                return

            body = self._read_json_body(max_bytes=262144 if is_slot_write else 32768)
            if body is None:
                return

            if is_slot_write:
                self._handle_slots_write("POST", path, body)
                return

            if path == "/api/clipboard/push":
                code, push_res = state.push_clipboard_to_phone(body)
                self._send_json(code, push_res)
                return

            if path == "/api/monitor_url/sync":
                sync_res = state.sync_monitor_anchor(
                    explicit_url=str(body.get("url") or "").strip(),
                    persist=bool(body.get("persist", True)),
                )
                self._send_json(200, sync_res)
                return

            if path == "/api/intervention/decision":
                decision = str(body.get("decision") or "").strip().lower()
                int_id = str(body.get("id") or "").strip() or None
                extend_sec = int(body.get("extend_sec") or 120)
                note = str(body.get("note") or "")
                try:
                    updated = state.intervention_store.submit_decision(
                        int_id, decision, extend_sec=extend_sec, note=note
                    )
                except ValueError as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                except LookupError as exc:
                    self._send_json(404, {"ok": False, "error": str(exc)})
                    return
                except RuntimeError as exc:
                    self._send_json(409, {"ok": False, "error": str(exc)})
                    return
                rc_info = state.trigger_safe_reconnect() if decision == "hid_open_mirror" else None
                self._send_json(200, {"ok": True, "intervention": updated, "reconnect": rc_info})
                return

            if path == "/api/reconnect_airplay":
                rc_info = state.trigger_safe_reconnect()
                self._send_json(200, {"ok": bool(rc_info.get("ok")), "reconnect": rc_info})
                return

            if path == "/api/remote/hid":
                code, resp_obj = state.execute_remote_hid(body)
                self._send_json(code, resp_obj)
                return

            if path == "/api/remote/release":
                state.release_remote_hid()
                self._send_json(200, {"ok": True, "released": True})
                return

            if path == "/api/lan_access":
                if "enabled" in body:
                    new_val = state.set_lan_enabled(bool(body["enabled"]))
                else:
                    new_val = state.set_lan_enabled(not state.is_lan_enabled())
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "lan_enabled": new_val,
                        "can_serve_lan": state.can_serve_lan,
                    },
                )
                return

            if path == "/api/settings":
                if body.get("reset"):
                    saved = state.settings_store.reset()
                else:
                    patch = body.get("settings")
                    if not isinstance(patch, dict):
                        patch = {
                            k: body[k]
                            for k in ("keep_awake", "hid", "scroll_capture", "monitor", "recovery")
                            if isinstance(body.get(k), dict)
                        }
                    saved = state.settings_store.update(patch)
                if "lan_enabled" in body and state.can_serve_lan:
                    state.set_lan_enabled(bool(body["lan_enabled"]))

                resp_payload: dict[str, Any] = {
                    "ok": True,
                    "settings": saved,
                    "monitor": self._monitor_info(True),
                }
                if body.get("apply_to_device"):
                    resp_payload["device_sync"] = state.sync_to_device(
                        saved, mode="all", persist=True
                    )
                    resp_payload["settings"] = state.settings_store.get()
                    resp_payload["monitor"] = self._monitor_info(True)
                self._send_json(200, resp_payload)
                return

            if path == "/api/keep_awake":
                current_ka = state.settings_store.get()["keep_awake"]
                ka_patch: dict[str, Any] = {}
                for key in ("enabled", "auto_on_session", "mode", "interval_sec", "ttl_sec", "jitter"):
                    if key in body and body[key] is not None:
                        ka_patch[key] = body[key]
                if not ka_patch:
                    ka_patch["enabled"] = not bool(current_ka["enabled"])
                saved = state.settings_store.update({"keep_awake": ka_patch})
                resp_payload = {
                    "ok": True,
                    "keep_awake": saved["keep_awake"],
                    "settings": saved,
                }
                if body.get("apply_to_device", True):
                    resp_payload["device_sync"] = state.sync_to_device(
                        saved,
                        mode="keep_awake",
                        persist=bool(body.get("persist", True)),
                    )
                    refreshed = state.settings_store.get()
                    resp_payload["settings"] = refreshed
                    resp_payload["keep_awake"] = refreshed["keep_awake"]
                    resp_payload["monitor"] = self._monitor_info(True)
                self._send_json(200, resp_payload)
                return

        def do_PUT(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            slot_kind, _, slot_raw = self._parse_slot_route(path)
            if slot_kind == "none" or slot_raw:
                self._send_json(404, {"ok": False, "error": "not_found"})
                return
            ok_access, _, _ = self._check_write_access(parsed, allow_lan=True)
            if not ok_access:
                return
            body = self._read_json_body(max_bytes=262144)
            if body is None:
                return
            self._handle_slots_write("PUT", path, body)

        def do_DELETE(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            slot_kind, _, slot_raw = self._parse_slot_route(path)
            if slot_kind == "none" or slot_raw:
                self._send_json(404, {"ok": False, "error": "not_found"})
                return
            ok_access, _, _ = self._check_write_access(parsed, allow_lan=True)
            if not ok_access:
                return
            self._handle_slots_write("DELETE", path, {})

    return MonitorHandler


def start_monitor_thread(
    host: str = "127.0.0.1",
    port: int = 8765,
    live_dir: Path | str | None = None,
    log_dir: Path | str | None = None,
    token: str | None = None,
    lan_enabled: bool | None = None,
    settings_path: Path | str | None = None,
    clipboard_path: Path | str | None = None,
    apply_device_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    read_device_fn: Callable[[], dict[str, Any]] | None = None,
    health_provider: Callable[[], dict[str, Any]] | None = None,
    reconnect_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    hid_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    advertise_url: str = "",
    auto_report_anchor: bool = False,
    anchor_device_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    auto_sync_device: bool = False,
) -> ThreadingHTTPServer:
    """Start Live Monitor HTTP server in a daemon thread (loopback bypasses token auth)."""
    resolved_token = (
        token if token is not None else os.environ.get("XIAO_MONITOR_TOKEN", "")
    ).strip()
    state = _MonitorState(
        live_dir=Path(live_dir) if live_dir is not None else None,
        log_dir=Path(log_dir) if log_dir is not None else None,
        token=resolved_token,
        bind_host=host,
        lan_enabled=lan_enabled,
        settings_path=settings_path,
        clipboard_path=clipboard_path,
        apply_device_fn=apply_device_fn,
        read_device_fn=read_device_fn,
        health_provider=health_provider,
        reconnect_fn=reconnect_fn,
        hid_fn=hid_fn,
        bound_port=port,
        advertise_url=advertise_url,
        anchor_device_fn=anchor_device_fn,
    )
    server = ThreadingHTTPServer((host, port), _make_handler(state))
    state.bound_port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, name="xiao-monitor", daemon=True)
    thread.start()
    if auto_sync_device or auto_report_anchor:
        def _startup_sync() -> None:
            # Serialize serial access so device pull and anchor report never contend on COM port.
            if auto_sync_device:
                state.sync_from_device()
            if auto_report_anchor:
                state.sync_monitor_anchor()

        threading.Thread(
            target=_startup_sync,
            name="xiao-startup-sync",
            daemon=True,
        ).start()
    return server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m vision.monitor_server",
        description="On-demand Live Monitor & Audit Inspector.",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--token", default=None, help="LAN access token (localhost still bypasses auth; defaults to $XIAO_MONITOR_TOKEN).")
    parser.add_argument("--lan-disabled", action="store_true", help="Start listening on --host with LAN access toggled off until enabled locally.")
    parser.add_argument("--advertise-url", default="", help="Explicit PC monitor base URL reported to ESP32 anchor (overrides auto-detected LAN IP).")
    parser.add_argument("--no-report-anchor", action="store_true", help="Do not auto-report monitor URL to ESP32 on startup.")
    parser.add_argument("--no-sync-device", action="store_true", help="Do not pull NVS settings from ESP32 on startup.")
    parser.add_argument("--live-dir", default=None)
    parser.add_argument("--log-dir", default=None)
    parser.add_argument("--settings-path", default=None)
    args = parser.parse_args(argv)

    has_public_override = bool(
        (args.advertise_url or "").strip() or os.environ.get("XIAO_MONITOR_PUBLIC_URL", "").strip()
    )
    should_report = (not args.no_report_anchor) and (
        (not is_loopback_address(args.host)) or has_public_override
    )

    srv = start_monitor_thread(
        host=args.host,
        port=args.port,
        live_dir=args.live_dir,
        log_dir=args.log_dir,
        token=args.token,
        lan_enabled=False if args.lan_disabled else None,
        settings_path=args.settings_path,
        advertise_url=args.advertise_url,
        auto_report_anchor=should_report,
        auto_sync_device=not args.no_sync_device,
    )
    bound_port = srv.server_address[1]
    print(f"Monitor dashboard listening at http://{args.host}:{bound_port}/", flush=True)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
    finally:
        srv.shutdown()
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
