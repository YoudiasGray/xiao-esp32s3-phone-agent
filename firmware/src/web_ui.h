#pragma once
#include <pgmspace.h>

static const char WEB_UI_HTML[] PROGMEM = R"rawliteral(<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no">
<title>XIAO ESP32S3 Plus 蓝牙键鼠控制台</title>
<style>
  :root {
    --bg: #0f172a; --card: #1e293b; --border: #334155; --text: #f8fafc;
    --muted: #94a3b8; --accent: #38bdf8; --ok: #22c55e; --warn: #f59e0b; --danger: #ef4444;
  }
  * { box-sizing: border-box; }
  body { margin: 0; padding: 14px; font-family: system-ui,-apple-system,sans-serif; background: var(--bg); color: var(--text); }
  .wrap { max-width: 960px; margin: 0 auto; display: grid; gap: 14px; }
  h1 { font-size: 1.25rem; margin: 0; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; }
  .badge { font-size: .78rem; padding: 4px 10px; border-radius: 999px; background: #0ea5e933; color: var(--accent); border: 1px solid #38bdf855; }
  .badge.ok { background: #22c55e22; color: var(--ok); border-color: #22c55e55; }
  .badge.warn { background: #f59e0b22; color: var(--warn); border-color: #f59e0b55; }
  .card { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 14px; }
  .card h2 { margin: 0 0 10px 0; font-size: 1rem; color: var(--accent); }
  .grid2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 10px; }
  .kv { background: #0f172a99; padding: 8px 10px; border-radius: 8px; font-size: .86rem; }
  .kv b { display: block; color: var(--muted); font-weight: 500; font-size: .76rem; margin-bottom: 2px; }
  .row { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; margin-top: 8px; }
  input, select, button { font: inherit; border-radius: 8px; border: 1px solid var(--border); padding: 8px 11px; }
  input, select { background: #0f172a; color: var(--text); flex: 1; min-width: 140px; }
  button { background: #2563eb; color: #fff; border-color: #3b82f6; cursor: pointer; font-weight: 500; }
  button.sec { background: #334155; border-color: #475569; }
  button.ok { background: #16a34a; border-color: #22c55e; }
  button.danger { background: #dc2626; border-color: #ef4444; }
  button:active { transform: scale(.98); }
  .slots { display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 10px; margin-top: 10px; max-height: 360px; overflow-y: auto; padding-right: 4px; }
  .slot { border: 1px solid var(--border); border-radius: 10px; padding: 10px; background: #0f172a77; }
  .slot.active { border-color: var(--ok); background: #22c55e14; }
  .ap-list { max-height: 200px; overflow-y: auto; display: grid; gap: 6px; margin-top: 8px; }
  .ap { display: flex; justify-content: space-between; align-items: center; padding: 7px 10px; background: #0f172a99; border: 1px solid var(--border); border-radius: 8px; cursor: pointer; font-size: .85rem; }
  .ap:hover { border-color: var(--accent); }
  #pad { width: 100%; height: 190px; background: #0f172a; border: 2px dashed #475569; border-radius: 12px; touch-action: none; display: flex; align-items: center; justify-content: center; color: var(--muted); user-select: none; margin-bottom: 8px; }
  pre { background: #020617; border: 1px solid var(--border); border-radius: 8px; padding: 10px; font-size: .78rem; max-height: 180px; overflow: auto; margin: 8px 0 0 0; white-space: pre-wrap; word-break: break-all; }
</style>
</head>
<body>
<div class="wrap">
  <h1>
    <span>XIAO ESP32S3 Plus 蓝牙键鼠控制台</span>
    <span>
      <span id="slotBadge" class="badge">SLOT: -</span>
      <span id="connBadge" class="badge">BLE: -</span>
    </span>
  </h1>

  <div class="card">
    <h2>1. 设备与网络状态</h2>
    <div class="grid2" id="statusGrid"></div>
    <div class="row">
      <button class="sec" onclick="refreshStatus()">刷新状态</button>
      <button class="sec" onclick="sendCmd({cmd:'led',state:'blink',count:3})">闪灯定位 (GPIO21)</button>
      <input id="apiTokenInput" placeholder="可选 API Token (若已设置)" oninput="localStorage.setItem('xiao_tok', this.value)">
    </div>
  </div>

  <div class="card">
    <h2>2. 多终端蓝牙槽位管理 (Slot 1 ~ 15)</h2>
    <div style="font-size:.8rem;color:var(--muted);margin-bottom:6px">板载 BOOT (GPIO0) 物理按键：短按（可连按）切换下一槽位并重启，长按 4 秒清除全部蓝牙绑定。</div>
    <div class="row">
      <select id="quickSlot"></select>
      <button class="ok" onclick="selectSlot(parseInt($('quickSlot').value, 10))">快速切换(重启)</button>
      <button class="danger" onclick="clearBonds()">清除当前蓝牙绑定</button>
    </div>
    <div class="slots" id="slotCards"></div>
  </div>

  <div class="card">
    <h2>3. Wi-Fi 网络配置</h2>
    <div class="row">
      <button onclick="scanWifi()">扫描附近 Wi-Fi</button>
      <button class="danger" onclick="forgetWifi()">忘记已保存 Wi-Fi</button>
    </div>
    <div class="ap-list" id="apList"></div>
    <div class="row" style="margin-top:10px">
      <input id="ssid" placeholder="Wi-Fi SSID">
      <input id="pass" type="password" placeholder="Wi-Fi 密码">
      <button class="ok" onclick="connectWifi()">连接并保存</button>
    </div>
  </div>

  <div class="card">
    <h2>4. 键鼠实时测试台</h2>
    <div id="pad">在此区域滑动控制指针 / 轻点左键单击</div>
    <div class="row">
      <input id="absX" type="number" step="0.05" min="0" max="1" value="0.5" placeholder="X (0~1)">
      <input id="absY" type="number" step="0.05" min="0" max="1" value="0.5" placeholder="Y (0~1)">
      <button onclick="sendAbs('mouse_goto')">定位 (Goto)</button>
      <button class="ok" onclick="sendAbs('tap')">精准点击 (Tap)</button>
      <button class="sec" onclick="sendAbs('long_press', {ms:700})">长按 700ms</button>
    </div>
    <div class="row">
      <button class="sec" onclick="sendCmd({cmd:'swipe',x1:0.5,y1:0.8,x2:0.5,y2:0.2,duration_ms:350})">绝对上滑</button>
      <button class="sec" onclick="sendCmd({cmd:'swipe',x1:0.5,y1:0.2,x2:0.5,y2:0.8,duration_ms:350})">绝对下滑</button>
      <button class="sec" onclick="sendCmd({cmd:'swipe',x1:0.85,y1:0.5,x2:0.15,y2:0.5,duration_ms:350})">绝对左滑</button>
      <button class="sec" onclick="sendCmd({cmd:'swipe',x1:0.15,y1:0.5,x2:0.85,y2:0.5,duration_ms:350})">绝对右滑</button>
    </div>
    <div class="row">
      <button onclick="sendCmd({cmd:'mouse_click',button:'left'})">左键</button>
      <button class="sec" onclick="sendCmd({cmd:'mouse_click',button:'right'})">右键</button>
      <button class="sec" onclick="sendCmd({cmd:'mouse_drag',dx:0,dy:-180,steps:12})">上滑</button>
      <button class="sec" onclick="sendCmd({cmd:'mouse_drag',dx:0,dy:180,steps:12})">下滑</button>
      <button class="sec" onclick="sendCmd({cmd:'mouse_drag',dx:-180,dy:0,steps:12})">左滑</button>
      <button class="sec" onclick="sendCmd({cmd:'mouse_drag',dx:180,dy:0,steps:12})">右滑</button>
    </div>
    <div class="row">
      <input id="txt" placeholder="输入要发送的英文/符号文本">
      <button onclick="sendText()">发送文本</button>
      <button class="sec" onclick="sendCmd({cmd:'key_tap',key:'ENTER'})">Enter</button>
      <button class="sec" onclick="sendCmd({cmd:'key_tap',key:'BACKSPACE'})">退格</button>
      <button class="sec" onclick="sendCmd({cmd:'key_tap',key:'ESC'})">Esc</button>
    </div>
    <pre id="log">等待操作...</pre>
  </div>

  <div class="card">
    <h2>5. 防锁屏保活 (Keep-Awake) &amp; HID 默认参数</h2>
    <div style="font-size:.8rem;color:var(--muted);margin-bottom:6px">配置保存在芯片 NVS（断电重启及刷写固件后仍保留）；TTL=0 为永久保活，默认采用无副作用 Left Ctrl 修饰键轻触防止锁屏（不触发打字或输入法切换）。</div>
    <div class="grid2" id="kaSummary"></div>
    <div class="row">
      <label style="font-size:.82rem;color:var(--muted)">模式
        <select id="kaMode" style="width:150px;flex:none">
          <option value="key_ctrl">键盘 Ctrl（推荐）</option>
          <option value="key_f15">键盘 F15</option>
          <option value="mouse">仅鼠标微动</option>
          <option value="both">键盘 + 鼠标</option>
        </select>
      </label>
      <label style="font-size:.82rem;color:var(--muted)">间隔(s) <input id="kaInterval" type="number" min="5" max="300" value="18" style="width:90px;flex:none"></label>
      <label style="font-size:.82rem;color:var(--muted)">TTL(s,0永久) <input id="kaTtl" type="number" min="0" max="86400" value="0" style="width:100px;flex:none"></label>
      <label style="font-size:.82rem;color:var(--muted)">抖动(raw) <input id="kaJitter" type="number" min="1" max="256" value="48" style="width:90px;flex:none"></label>
      <button class="ok" onclick="saveKeepAwake(true, true)">开启保活</button>
      <button class="danger" onclick="saveKeepAwake(false, true)">关闭保活</button>
      <button class="sec" onclick="saveKeepAwake(null, true)">保存默认(NVS)</button>
    </div>
    <div class="row" style="margin-top:10px">
      <label style="font-size:.82rem;color:var(--muted)"><input id="hidWakeNudge" type="checkbox" checked style="width:auto;min-width:0;flex:none"> Tap唤醒微扰动</label>
      <label style="font-size:.82rem;color:var(--muted)">Tap前延时(ms) <input id="hidPreDelay" type="number" min="10" max="500" value="80" style="width:86px;flex:none"></label>
      <label style="font-size:.82rem;color:var(--muted)">Tap按住(ms) <input id="hidHoldMs" type="number" min="15" max="500" value="55" style="width:86px;flex:none"></label>
      <label style="font-size:.82rem;color:var(--muted)">Swipe末端停顿(ms) <input id="hidSwipeEnd" type="number" min="0" max="1000" value="120" style="width:92px;flex:none"></label>
      <button class="ok" onclick="saveHidDefaults()">保存 HID 默认参数</button>
    </div>
  </div>
</div>

<script>
const $ = id => document.getElementById(id);
$('apiTokenInput').value = localStorage.getItem('xiao_tok') || '';

function log(obj) {
  $('log').textContent = typeof obj === 'string' ? obj : JSON.stringify(obj, null, 2);
}

async function api(path, method = 'GET', body = null) {
  const headers = {'Content-Type': 'application/json'};
  const tok = $('apiTokenInput').value.trim();
  if (tok) headers['X-API-Token'] = tok;
  const res = await fetch(path, {method, headers, body: body ? JSON.stringify(body) : null});
  return await res.json();
}

async function sendCmd(payload) {
  try {
    const r = await api('/api/cmd', 'POST', payload);
    log(r);
    return r;
  } catch (e) {
    log('请求失败: ' + e);
  }
}

async function refreshStatus() {
  try {
    const d = await api('/api/status');
    $('slotBadge').textContent = 'SLOT ' + (d.ble_slot || '-') + ' (' + (d.ble_name || '-') + ')';
    $('connBadge').textContent = d.ble_connected ? ('已连: ' + (d.ble_peer || 'BLE')) : 'BLE 广播等待配对';
    $('connBadge').className = 'badge ' + (d.ble_connected ? 'ok' : 'warn');

    const wifiText = d.wifi_connected
      ? ('已连 ' + d.wifi_ssid + ' (' + d.wifi_rssi + ' dBm) | IP: ' + d.wifi_ip)
      : ('未连路由器' + (d.wifi_last_reason_text ? (' (' + d.wifi_last_reason_text + ')') : '') + ' | AP: ' + (d.ap_ip || '-'));

    const kvs = [
      ['固件版本 / 板型', (d.fw_version || '-') + ' / ' + (d.board_variant || '-')],
      ['设备名称 / mDNS', (d.ble_name || '-') + ' / http://' + (d.mdns || 'xiao-hid') + '.local'],
      ['Wi-Fi 状态 / IP', wifiText],
      ['PC 监控台锚点', d.monitor_url || '未上报 (启动监控台自动同步)'],
      ['热点兜底 (AP)', d.ap_active ? (d.ap_ssid + ' (' + d.ap_ip + ')') : '已关闭'],
      ['指针模式 / 坐标', (d.hid_pointer_mode || 'absolute') + ' (' + (d.abs_x ?? '-') + ', ' + (d.abs_y ?? '-') + ')'],
      ['芯片 / PSRAM / 温度', (d.chip_model || '-') + ' | PSRAM ' + Math.round((d.psram_free || 0) / 1024) + ' KB | ' + (d.temp_c || '-') + ' °C'],
    ];
    $('statusGrid').innerHTML = kvs.map(([k, v]) => `<div class="kv"><b>${k}</b>${v}</div>`).join('');

    const kaState = d.keep_awake_enabled
      ? ('开启 [' + (d.keep_awake_mode || 'key_ctrl') + '] (剩余 ' + (d.keep_awake_ttl_sec ? (d.keep_awake_remaining_sec + 's') : '不限时') + ', 脉冲 ' + (d.keep_awake_pulses || 0) + ')')
      : ('关闭 [' + (d.keep_awake_mode || 'key_ctrl') + '] (累计脉冲 ' + (d.keep_awake_pulses || 0) + ')');
    $('kaSummary').innerHTML = [
      ['保活运行状态', kaState],
      ['HID 默认参数', 'Nudge=' + (d.hid_tap_wake_nudge !== false) + ' | Pre=' + (d.hid_tap_pre_delay_ms ?? 80) + 'ms | Hold=' + (d.hid_tap_hold_ms ?? 55) + 'ms | SwipeEnd=' + (d.hid_swipe_hold_end_ms ?? 120) + 'ms'],
    ].map(([k, v]) => `<div class="kv"><b>${k}</b>${v}</div>`).join('');
    const ae = document.activeElement;
    if (ae !== $('kaMode') && d.keep_awake_mode != null) $('kaMode').value = d.keep_awake_mode;
    if (ae !== $('kaInterval') && d.keep_awake_interval_sec != null) $('kaInterval').value = d.keep_awake_interval_sec;
    if (ae !== $('kaTtl') && d.keep_awake_ttl_sec != null) $('kaTtl').value = d.keep_awake_ttl_sec;
    if (ae !== $('kaJitter') && d.keep_awake_jitter != null) $('kaJitter').value = d.keep_awake_jitter;
    if (ae !== $('hidWakeNudge') && d.hid_tap_wake_nudge != null) $('hidWakeNudge').checked = !!d.hid_tap_wake_nudge;
    if (ae !== $('hidPreDelay') && d.hid_tap_pre_delay_ms != null) $('hidPreDelay').value = d.hid_tap_pre_delay_ms;
    if (ae !== $('hidHoldMs') && d.hid_tap_hold_ms != null) $('hidHoldMs').value = d.hid_tap_hold_ms;
    if (ae !== $('hidSwipeEnd') && d.hid_swipe_hold_end_ms != null) $('hidSwipeEnd').value = d.hid_swipe_hold_end_ms;

    const slots = d.slots || [];
    $('quickSlot').innerHTML = slots.map(s =>
      `<option value="${s.slot}" ${s.active ? 'selected' : ''}>Slot ${s.slot} (${s.ble_name}) - ${s.name || ''}</option>`
    ).join('');
    $('slotCards').innerHTML = slots.map(s => `
      <div class="slot ${s.active ? 'active' : ''}">
        <div><b>Slot ${s.slot}</b> ${s.active ? '<span class="badge ok">当前激活</span>' : ''}</div>
        <div style="font-size:.78rem;color:var(--muted);margin:4px 0">BLE名: ${s.ble_name} | 地址: ${s.ble_addr}</div>
        <div class="row">
          <input id="sname_${s.slot}" value="${s.name || ''}" placeholder="终端备注">
          <button class="sec" onclick="renameSlot(${s.slot})">改名</button>
          ${s.active ? '' : `<button class="ok" onclick="selectSlot(${s.slot})">切换(重启)</button>`}
        </div>
      </div>`).join('');
  } catch (e) {
    log('刷新状态失败: ' + e);
  }
}

async function selectSlot(slot) {
  const r = await api('/api/ble/slot', 'POST', {slot});
  log(r);
  if (r.rebooting) setTimeout(refreshStatus, 4500);
}

async function renameSlot(slot) {
  const name = $('sname_' + slot).value.trim();
  const r = await api('/api/ble/rename', 'POST', {slot, name});
  log(r);
  refreshStatus();
}

async function clearBonds() {
  const r = await api('/api/ble/clear_bonds', 'POST', {});
  log(r);
  refreshStatus();
}

async function saveKeepAwake(enabled, persist) {
  const payload = {
    mode: $('kaMode').value || 'key_ctrl',
    interval_sec: parseInt($('kaInterval').value, 10) || 18,
    ttl_sec: parseInt($('kaTtl').value, 10) || 0,
    jitter: parseInt($('kaJitter').value, 10) || 48,
    persist: !!persist,
  };
  if (enabled !== null) payload.enabled = !!enabled;
  const r = await api('/api/keep_awake', 'POST', payload);
  log(r);
  refreshStatus();
}

async function saveHidDefaults() {
  const r = await api('/api/hid/config', 'POST', {
    tap_wake_nudge: $('hidWakeNudge').checked,
    tap_pre_delay_ms: parseInt($('hidPreDelay').value, 10) || 80,
    tap_hold_ms: parseInt($('hidHoldMs').value, 10) || 55,
    swipe_hold_end_ms: parseInt($('hidSwipeEnd').value, 10) || 0,
  });
  log(r);
  refreshStatus();
}

async function scanWifi() {
  $('apList').innerHTML = '<div class="kv">正在扫描...</div>';
  const r = await api('/api/wifi/scan');
  if (!r.ok) { $('apList').innerHTML = ''; log(r); return; }
  $('apList').innerHTML = (r.networks || []).map(n => `
    <div class="ap" onclick="$('ssid').value='${(n.ssid || '').replace(/'/g, "\\'")}'">
      <span>${n.ssid || '<隐藏网络>'}</span>
      <span style="color:var(--muted)">CH${n.ch} | ${n.rssi} dBm</span>
    </div>`).join('');
}

async function connectWifi() {
  const r = await api('/api/wifi/connect', 'POST', {ssid: $('ssid').value.trim(), password: $('pass').value});
  log(r);
  setTimeout(refreshStatus, 1000);
}

async function forgetWifi() {
  const r = await api('/api/wifi/forget', 'POST', {});
  log(r);
  refreshStatus();
}

function sendText() {
  const t = $('txt').value;
  if (!t) return;
  sendCmd({cmd: 'key_text', text: t});
}

function sendAbs(cmd, extra = {}) {
  const x = parseFloat($('absX').value);
  const y = parseFloat($('absY').value);
  sendCmd({cmd, x: Number.isFinite(x) ? x : 0.5, y: Number.isFinite(y) ? y : 0.5, ...extra});
}

(() => {
  const pad = $('pad');
  let down = false, moved = false, lx = 0, ly = 0, accX = 0, accY = 0, timer = null;
  function flushMove() {
    timer = null;
    const dx = Math.round(accX), dy = Math.round(accY);
    accX = 0; accY = 0;
    if (dx !== 0 || dy !== 0) sendCmd({cmd: 'mouse_move', dx, dy});
  }
  pad.addEventListener('pointerdown', e => {
    down = true; moved = false; lx = e.clientX; ly = e.clientY;
    pad.setPointerCapture(e.pointerId);
  });
  pad.addEventListener('pointermove', e => {
    if (!down) return;
    const dx = (e.clientX - lx) * 1.4, dy = (e.clientY - ly) * 1.4;
    lx = e.clientX; ly = e.clientY;
    if (Math.abs(dx) > 1 || Math.abs(dy) > 1) moved = true;
    accX += dx; accY += dy;
    if (!timer) timer = setTimeout(flushMove, 45);
  });
  pad.addEventListener('pointerup', () => {
    down = false;
    if (timer) { clearTimeout(timer); flushMove(); }
    if (!moved) sendCmd({cmd: 'mouse_click', button: 'left'});
  });
})();

refreshStatus();
setInterval(refreshStatus, 8000);
</script>
</body>
</html>
)rawliteral";
