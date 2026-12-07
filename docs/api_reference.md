# 接口与协议参考（API & Protocol Reference）

本文档汇总硬件 **HTTP REST API**、**USB 串口 / BLE GATT JSON-Line 协议**、**30 个 MCP 工具定义**、**CLI 工具用法**与 **Playbook YAML Schema**。

---

## 1. HTTP REST API（ESP32-S3 板端 `80` 端口）

- 鉴权：当板端配置了 `api_token`（通过 `set_token`）时，需在请求头携带 `X-API-Token: <token>` 或 `Authorization: Bearer <token>`。
- 指针坐标规范：`x`、`y`、`x1`、`y1`、`x2`、`y2` 为归一化浮点数 **`[0.0, 1.0]`**，固件自动钳位并映射为 `0..32767`。

| 方法 | 路径 | 请求体示例 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/api/status` | - | 查询固件版本/板型、`ble_max_slots`（`15`）、`boot_button_gpio`、芯片温度、PSRAM、Wi-Fi/AP IP、BLE 连接、15 槽位列表及当前绝对坐标 |
| `GET` | `/api/wifi/scan` | - | 扫描附近 2.4GHz Wi-Fi 热点列表 |
| `POST` | `/api/wifi/connect` | `{"ssid":"MyWiFi","password":"***"}` | 连接并持久化 Wi-Fi 凭证 |
| `POST` | `/api/wifi/forget` | `{}` | 清除已保存 Wi-Fi 并拉起兜底热点 `XIAO-S3-Setup` |
| `POST` | `/api/ble/slot` | `{"slot":2,"name":"iPhone"}` | 切换 BLE 槽位（`1..15`，变更会触发重启） |
| `POST` | `/api/ble/rename` | `{"slot":2,"name":"主力机"}` | 修改槽位备注名 |
| `POST` | `/api/ble/clear_bonds` | `{}` | 清除当前槽位蓝牙配对记录 |
| `POST` | `/api/hid/mouse/goto` | `{"x":0.5,"y":0.5}` | 绝对坐标指针定位（不点击） |
| `POST` | `/api/hid/tap` | `{"x":0.5,"y":0.5,"button":"left","count":1,"wake_nudge":true,"pre_delay_ms":80,"hold_ms":55}` | 绝对坐标点击（支持 `wake_nudge` 微扰动唤醒 iOS AssistiveTouch 游标、`pre_delay_ms` 与 `hold_ms`） |
| `POST` | `/api/hid/long_press` | `{"x":0.5,"y":0.5,"ms":700}` | 绝对坐标长按（`100..5000 ms`） |
| `POST` | `/api/hid/swipe` | `{"x1":0.5,"y1":0.8,"x2":0.5,"y2":0.2,"duration_ms":350,"hold_end_ms":120}` | 归一化平滑滑动（`80..3000 ms`，`hold_end_ms` `0..1000 ms` 末端按住防惯性，返回含 `hold_end_ms`） |
| `POST` | `/api/hid/mouse/move` | `{"dx":40,"dy":-20,"wheel":0}` | 相对位移/滚轮（基于当前绝对坐标累加） |
| `POST` | `/api/hid/mouse/click` | `{"button":"left","count":1}` | 在当前指针位置点击 |
| `POST` | `/api/hid/mouse/drag` | `{"dx":0,"dy":-180,"steps":12}` | 基于当前位置的相对平滑拖拽 |
| `POST` | `/api/hid/key/text` | `{"text":"Hello"}` | 发送 ASCII 字符串按键 |
| `POST` | `/api/hid/key/tap` | `{"key":"SPACE","mods":["CMD"]}` | 发送单键或组合键（支持 `CTRL`/`SHIFT`/`ALT`/`CMD`/`WIN`/`GUI` 等） |
| `POST` | `/api/hid/batch` | `{"steps":[{"cmd":"tap","x":0.5,"y":0.5},{"cmd":"wait","ms":200}]}` | 批量顺序执行多个 HID 动作与 `wait` |
| `POST` | `/api/keep_awake` | `{"enabled":true,"interval_sec":18,"ttl_sec":600,"jitter":48,"persist":false}` | 控制防锁屏保活开关与参数（`interval_sec`: `5..300`, `ttl_sec`: `0..86400`, `jitter`: `1..256`） |
| `POST` | `/api/hid/config` | `{"tap_wake_nudge":true,"tap_pre_delay_ms":80,"tap_hold_ms":55,"swipe_hold_end_ms":120}` | 配置并持久化 NVS 默认 HID 手势参数 |
| `POST` | `/api/cmd` | `{"cmd":"ping"}` | 通用 JSON 指令直通入口 |

---

## 2. USB 串口 & BLE GATT JSON-Line 协议

- **USB 串口参数**：`115200` baud，原生 ESP32-S3 USB-Serial/JTAG，每行一条单行 JSON（`\n` 结尾），返回单行 JSON。
- **BLE GATT Service UUID**：
  - Service：`6e400001-b5a3-f393-e0a9-e50e24dcca9e`
  - RX Characteristic（Write / Write-NR）：`6e400002-b5a3-f393-e0a9-e50e24dcca9e`
  - TX Characteristic（Read / Notify）：`6e400003-b5a3-f393-e0a9-e50e24dcca9e`
- **常用指令 `cmd`**：
  `ping`、`info` / `config_get`、`psram_test`、`led`、`wifi_scan`、`wifi_connect`、`wifi_status`、`wifi_forget`、`ble_status`、`ble_clear_bonds`、`set_slot`、`rename_slot`、`set_token`、`keep_awake`、`hid_config_set`、`mouse_goto`、`tap`、`long_press`、`swipe`、`mouse_move`、`mouse_click`、`mouse_down`、`mouse_up`、`mouse_drag`、`key_tap`、`key_text`、`hid_batch`。
- **常见错误码**：`ble_not_connected`、`missing_xy`、`unsupported_key`、`unknown_hid_cmd`、`unknown_cmd`、`invalid_json: ...`。

---

## 3. MCP Server 工具清单（`python -m mcp_server.server`）

- **Prompt**：`phone_agent_workflow(goal, platform="auto")`
- **设备与视觉（4 个）**：
  - `device_status()`
  - `switch_ble_slot(slot)`（支持 `1..15`）
  - `capture_screen(source="auto", target="", auto_crop=True, max_dim=1280)` — 支持 `auto|live|android|window`，返回 `[json_meta, Image]`
  - `scroll_capture_series(note="", source="auto", target="", out_dir="", max_pages=None, x1=0.5, y1=None, x2=0.5, y2=None, duration_ms=None, hold_end_ms=None, settle_sec=None, top_ignore=0.10, bottom_ignore=0.14, right_ignore=0.06, min_overlap_ratio=None, max_backtracks=2, auto_crop=True, max_dim=1280)` — 长列表自动翻页抓拍原语（缺省从 `PlatformSettingsStore` 读取参数），带中间带触底检测、重叠率校验/过冲回拉补拍，输出 `logs/captures/<batch_id>/page_XXX.png` 与 `manifest.json`
- **物理蓝牙 HID 与平台设置控制（14 个）**：
  - `phone_tap(x, y, button="left", count=1, wake_nudge=None, pre_delay_ms=None, hold_ms=None)`（缺省读取 `PlatformSettingsStore.hid`）
  - `phone_long_press(x, y, ms=700, button="left")`
  - `phone_swipe(x1, y1, x2, y2, duration_ms=350, button="left", hold_end_ms=None)`（缺省读取 `PlatformSettingsStore.hid.swipe_hold_end_ms`）
  - `phone_goto(x, y)`
  - `phone_type_text(text)`
  - `phone_key_tap(key, mods=None)`
  - `phone_batch(steps)`
  - `phone_spotlight_run(query, ime_commit=True, verify_capture=False, spotlight_wait_sec=0.45, search_wait_sec=0.45, ime_commit_wait_sec=0.18, launch_wait_sec=1.0, source="auto", target="", max_dim=1280)` — L2 确定性启动/快捷指令原语：`Cmd+Space` 唤起 Spotlight → `key_text` → `ENTER`（`ime_commit=True` 发双回车以提交 iOS 中文输入法），可选等待并截屏校验
  - `phone_check_connection(attempt_reconnect=False)` — 检查 BLE 连接与加密状态、AirPlay 推流新鲜度、当前等待确认弹窗状态，并可在 `attempt_reconnect=True` 时执行受 `require_target_verification` 保护的安全重连探测
  - `phone_keep_awake(enabled=None, interval_sec=None, ttl_sec=None, jitter=None, persist=False)` — 控制并同步板端防锁屏保活
  - `phone_clipboard_set(content, slot=1)` — 将大段中文/代码/链接写入平台共享文本剪贴板指定槽位（`1..10`）
  - `phone_clipboard_get(slot=0)` — 读取共享文本剪贴板指定槽位（`1..10`），`slot=0` 返回全部 10 个槽位
  - `platform_settings_get()` — 读取 `logs/platform_settings.json` 当前配置
  - `platform_settings_update(patch=None, reset=False, apply_to_device=False)` — 更新/重置平台参数（自动钳位），可选下发至开发板
- **Android ADB 快捷工具（3 个）**：
  - `android_list_apps(third_party_only=True, keyword="", serial="")`
  - `android_launch_app(package, serial="")`
  - `android_foreground_app(serial="")`
- **自学习 Playbook 引擎（6 个）**：
  - `playbook_search(query, platform="any", limit=5)`（检索 `builtin` + `XIAO_PLAYBOOK_DIRS` 插件 + `local`）
  - `playbook_list(platform="any", scope="all")`（支持 `scope: all|builtin|local|plugin`）
  - `playbook_get(playbook_id)`
  - `playbook_learn(title, platform, steps, triggers, summary="", playbook_id="", execution_mode="hid_ui_steps", preconditions=None, pitfalls=None, source="user_taught")`
  - `playbook_record_outcome(playbook_id, success, note="", new_pitfall="")`（只读 `plugin` 仅更新内存统计，不改写插件源文件）
  - `playbook_delete(playbook_id)`（禁止删除 `builtin` 与 `plugin`）
- **执行审计与全链路日志（3 个，共 30 个工具）**：
  - `session_start(request, platform="ios", analysis="", plan="", playbook_id="")`（`auto_on_session=true` 时自动开启板端保活）
  - `session_finish(status="completed", actual_outcome="", lessons="", session_id="")`（`auto_on_session=true` 时自动关闭板端保活）
  - `session_history(limit=10, session_id="")`
- **本地前后台可视化监控台与配置中心（`http://127.0.0.1:8765/`）**：
  - `GET /`：手机实时画面 + 点击/滑动红框标注 + 保活状态徽标 + 会话分析/执行步骤/截图预览页
  - `GET /settings`：专用中文平台设置页（Keep-Awake、HID 默认值、Scroll Capture、监控台与局域网访问、连接恢复/安全重连与超时保护）
  - `GET /clipboard`：跨端**共享文本剪贴板**页面（10 个文本槽位，`GET/PUT/POST/DELETE /api/slots`、`GET/PUT/POST/DELETE /api/slots/<id>`、`GET /api/slots/<id>/raw`，局域网非 HTTPS 下自动兼容 Safari `execCommand('copy')` 复制；局域网读写需已开启局域网开关并通过 Token 鉴权）
  - `GET /api/health`、`GET /api/live.jpg`、`GET /api/latest`（含 `settings`、`airplay_health`、`intervention`）、`GET /api/settings`、`GET /api/sessions`、`GET /api/sessions/<id>`、`GET /api/sessions/<id>/frames/<file>`
  - `POST /api/intervention/decision`、`POST /api/reconnect_airplay`（本机或已授权局域网可提交继续/延长/安全开镜像/中止决策；开镜像严格遵守不盲点策略）
  - `POST /api/remote/hid`、`POST /api/remote/release`（**严格仅限本机回环访问**，用于监控台网页实时接管 iPhone 键鼠；支持 `tap` / `long_press` / `swipe` / `mouse_goto` / `key_tap` / `key_text` 串行转发，闲置 2 秒或关闭接管时自动释放串口）
  - `POST /api/settings`、`POST /api/keep_awake`、`POST /api/lan_access`（**严格仅限本机回环访问**，非本机返回 `403 localhost_only`）

---

## 4. Playbook YAML Schema（`playbooks/builtin/` & `playbooks/local/`）

```yaml
id: string                  # ASCII kebab-case 唯一标识
title: string               # 中文/英文可读标题
platform: ios|android|any   # 目标平台
execution_mode: adb_command|hid_ui_steps|shortcut_hotkey|hybrid
summary: string             # 适用场景简述
triggers: [string, ...]     # 自然语言触发短语列表
preconditions: [string, ...]
steps:
  - action: string          # MCP 工具名或动作标识
    args: { ... }
    note: string
pitfalls: [string, ...]     # 避坑提示
source: builtin|user_taught|agent_verified
confidence: high|medium|low # 根据 success_count / fail_count 自动演化
success_count: int
fail_count: int
last_used_at: string        # ISO-8601
updated_at: string          # ISO-8601
```

---

## 5. PC CLI 工具命令速查

```bash
# 1. USB 串口客户端
python host/xiao_client.py info
python host/xiao_client.py click-at 0.5 0.5
python host/xiao_client.py swipe 0.5 0.8 0.5 0.2 --duration 350
python host/xiao_client.py tap SPACE --mods CMD

# 2. BLE GATT / 局域网 HTTP 客户端
python host/xiao_ble_cli.py scan
python host/xiao_ble_cli.py status
python host/xiao_ble_cli.py --http 192.168.144.1 click-at 0.5 0.5

# 3. PC 屏幕采集工具
python -m vision.screen_capture targets --all
python -m vision.screen_capture window --title UxPlay
python -m vision.screen_capture android
```
