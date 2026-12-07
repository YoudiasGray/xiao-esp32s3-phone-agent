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
import sys
import threading
from typing import Any
from urllib.parse import parse_qs, urlparse

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from mcp_server.audit_logger import AuditLogger  # noqa: E402
from vision.screen_capture import (  # noqa: E402
    default_live_dir,
    find_latest_live_frame,
)

SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
TOKEN_COOKIE_NAME = "xiao_monitor_token"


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
  .layout { display: grid; grid-template-columns: minmax(300px, 430px) 1fr; gap: 16px; align-items: start; }
  @media (max-width: 900px) { .layout { grid-template-columns: 1fr; } }
  .card { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 14px; }
  .card h2 { margin: 0 0 10px 0; font-size: .98rem; color: var(--accent); }
  .stage { position: relative; background: #020617; border: 1px solid var(--border); border-radius: 10px; min-height: 320px; display: flex; align-items: center; justify-content: center; overflow: hidden; }
  .stage img { display: block; width: 100%; height: auto; }
  .stage canvas { position: absolute; inset: 0; width: 100%; height: 100%; pointer-events: none; }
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
  <h1>XIAO Phone Agent — 实时监控 & 审计排查台（关闭网页即退回纯后台）</h1>
  <div class="controls">
    <span id="liveBadge" class="pill">LIVE: 等待画面</span>
    <button id="lanToggleBtn" class="sec" style="display:none" onclick="toggleLanAccess()">局域网访问：已关闭</button>
    <button id="pauseBtn" class="sec" onclick="togglePause()">暂停刷新</button>
    <button id="overlayBtn" class="sec" onclick="toggleOverlay()">隐藏操作标注</button>
    <button class="sec" onclick="refreshAll()">立即刷新</button>
  </div>
</div>

<div class="layout">
  <div class="card">
    <h2>1. 手机实时画面 + 最新动作标注</h2>
    <div class="stage" id="stage">
      <img id="liveImg" alt="iPhone Live Screen" style="display:none">
      <canvas id="overlayCanvas"></canvas>
      <div id="emptyHint" class="empty">
        当前后台尚未收到投屏画面。<br>
        请确认已启动 <code>python -m vision.headless_airplay</code> 并在 iPhone 控制中心 → 屏幕镜像点击 <b>XIAO-Phone-Agent</b>。
      </div>
    </div>
    <div id="latestBox" class="meta-box">最近动作：暂无</div>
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
let selectedSessionId = '';
let latestOverlay = null;
let lanEnabled = false;

function togglePause() {
  paused = !paused;
  $('pauseBtn').textContent = paused ? '恢复刷新' : '暂停刷新';
}

function updateLanButton(mon) {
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
  if (!showOverlay || !latestOverlay) return;

  const w = canvas.width, h = canvas.height;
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
    const act = latest.latest_action || {};
    latestOverlay = act.overlay || null;
    $('latestBox').textContent = act.action
      ? `最近动作: [${act.ok ? 'OK' : 'FAIL'}] ${act.action} (${act.summary || ''}) @ ${act.timestamp || ''}`
      : '最近动作：暂无';
    fetchLiveFrame(latest);
    if (act.session_id && (!selectedSessionId || selectedSessionId === act.session_id)) {
      selectedSessionId = act.session_id;
      const sr = await fetch('/api/sessions/' + encodeURIComponent(selectedSessionId));
      if (sr.ok) renderSession(await sr.json());
    }
  }
  await refreshSessionsList();
}

refreshAll();
setInterval(() => { if (!paused) refreshAll(); }, 700);
window.addEventListener('resize', drawOverlay);
</script>
</body>
</html>
"""


class _MonitorState:
    def __init__(
        self,
        live_dir: Path | None,
        log_dir: Path | None,
        token: str = "",
        bind_host: str = "127.0.0.1",
        lan_enabled: bool | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self.live_dir = Path(live_dir) if live_dir is not None else default_live_dir()
        self.audit = AuditLogger(log_dir=log_dir)
        self.token = (token or "").strip()
        self.bind_host = bind_host
        self.can_serve_lan = not is_loopback_address(bind_host)
        self._lan_enabled = self.can_serve_lan if lan_enabled is None else bool(lan_enabled)

    def is_lan_enabled(self) -> bool:
        with self._lock:
            return self._lan_enabled

    def set_lan_enabled(self, enabled: bool) -> bool:
        with self._lock:
            self._lan_enabled = bool(enabled)
            return self._lan_enabled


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

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            client_ip = self.client_address[0] if self.client_address else ""
            is_local = is_loopback_address(client_ip)

            if not is_local and not state.is_lan_enabled():
                if path in ("/", "/index.html"):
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
                if path in ("/", "/index.html"):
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
                if path in ("/", "/index.html"):
                    self.send_response(302)
                    self.send_header("Location", "/")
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

            if path == "/api/latest":
                frame_path, age_sec = find_latest_live_frame(live_dir=state.live_dir)
                latest_action = state.audit.get_latest_action()
                sessions = state.audit.list_sessions(limit=1)
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "live_frame": {
                            "dir": str(state.live_dir),
                            "available": frame_path is not None,
                            "age_sec": age_sec,
                        },
                        "monitor": {
                            "is_localhost": is_local,
                            "can_serve_lan": state.can_serve_lan,
                            "lan_enabled": state.is_lan_enabled(),
                            "token_configured": bool(state.token),
                        },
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
            if parsed.path != "/api/lan_access":
                self._send_json(404, {"ok": False, "error": "not_found"})
                return

            client_ip = self.client_address[0] if self.client_address else ""
            if not is_loopback_address(client_ip):
                self._send_json(
                    403,
                    {
                        "ok": False,
                        "error": "localhost_only",
                        "message": "仅允许本机修改局域网访问开关",
                    },
                )
                return

            raw_len = int(self.headers.get("Content-Length") or "0")
            body: dict[str, Any] = {}
            if 0 < raw_len <= 4096:
                try:
                    parsed_body = json.loads(self.rfile.read(raw_len).decode("utf-8"))
                    if isinstance(parsed_body, dict):
                        body = parsed_body
                except Exception:
                    self._send_json(400, {"ok": False, "error": "invalid_json"})
                    return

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

    return MonitorHandler


def start_monitor_thread(
    host: str = "127.0.0.1",
    port: int = 8765,
    live_dir: Path | str | None = None,
    log_dir: Path | str | None = None,
    token: str | None = None,
    lan_enabled: bool | None = None,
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
    )
    server = ThreadingHTTPServer((host, port), _make_handler(state))
    thread = threading.Thread(target=server.serve_forever, name="xiao-monitor", daemon=True)
    thread.start()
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
    parser.add_argument("--live-dir", default=None)
    parser.add_argument("--log-dir", default=None)
    args = parser.parse_args(argv)

    srv = start_monitor_thread(
        host=args.host,
        port=args.port,
        live_dir=args.live_dir,
        log_dir=args.log_dir,
        token=args.token,
        lan_enabled=False if args.lan_disabled else None,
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
