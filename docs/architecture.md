# 系统架构设计（Architecture）

本项目采用 **“AI 大脑 + PC 视觉感知（眼）+ ESP32-S3 BLE HID 执行（手）+ Playbook 本地经验沉淀”** 的松耦合闭环架构，兼容 **iOS（免越狱）** 与 **Android**。

---

## 1. 整体架构图

```mermaid
flowchart LR
    AI["AI Agent (Antigravity / Claude / Codex / Gemini)"]
    MCP["MCP Server (mcp_server/server.py)"]
    PB["PlaybookStore (builtin YAML + private local YAML)"]
    VIS["Vision Eye (vision/screen_capture.py)"]
    TR["XiaoTransport (USB Serial / LAN HTTP / PC BLE)"]
    ADB["Android ADB (pm / dumpsys / screencap)"]
    ESP["XIAO ESP32S3 / Plus (NimBLE 3-Slot Absolute HID + Web/API)"]
    IOS["iPhone (AirPlay Mirror + BLE HID + AssistiveTouch)"]
    AND["Android (USB/Wireless ADB + BLE HID / scrcpy)"]

    AI <-- "MCP stdio / Tools & Prompt" --> MCP
    MCP --> PB
    MCP --> VIS
    MCP --> TR
    MCP --> ADB
    VIS <-- "PrintWindow + Auto Crop" --> IOS
    VIS <-- "ADB screencap / scrcpy" --> AND
    ADB --> AND
    TR --> ESP
    ESP -- "BLE Absolute HID + Keyboard" --> IOS
    ESP -- "BLE Absolute HID + Keyboard" --> AND
```

---

## 2. 四大核心子系统

### 2.1 执行层（`firmware/` — “手”）
- **15 槽位独立 BLE 身份（`Slot 1 ~ 15`）与物理按键切换**：基于芯片 base eFuse MAC 为每个槽位派生独立的随机静态 BLE MAC（高位 `0xC0`）及设备名 `XIAO-HID-S1..S15`（NimBLE 同步调大至 `MAX_BONDS=16`、`MAX_CCCDS=64`），避免多台手机抢连同一蓝牙广播；支持板载 `BOOT (GPIO0)` 短按连切槽位与长按 4 秒清绑定。
- **BLE 复合 HID**：
  - Report ID 1：8 字节标准 Boot Keyboard + 1 字节 LED Output，支持 `CMD/CTRL/ALT/SHIFT` 组合键与全键盘控制。
  - Report ID 2：6 字节 **绝对坐标鼠标**（`X/Y: 0..32767`、滚轮、3 按键），严格遵守 iOS `AssistiveTouch` “先移动 → 延时 → 按下/抬起” 分包时序：`tap` 默认读取 NVS 可配置参数 `cfgTapWakeNudge`/`cfgTapPreDelayMs`/`cfgTapHoldMs`（缺省 `true / 80ms / 55ms`）；`swipe` 默认读取 NVS `cfgSwipeHoldEndMs`（缺省 `120ms`）在抬手前按住防惯性过冲，同时向下兼容相对 `mouse_move`。
- **固件防锁屏保活（`tickKeepAwake`）**：
  - 所有真实 HID 手势均刷新 `lastHidActivityMs`；开机默认关闭 `keepAwakeEnabled` 以保证安全。
  - 仅在 `keepAwakeEnabled && bleConnected && bleEncrypted && currentMouseButtons == 0` 时工作：达到 `ttl_sec` 自动关闭，否则每隔 `interval_sec`（`5..300s`）向相反方向微幅抖动 `±jitter`（`1..256` 原始单位），并可通过串口/BLE/HTTP（`POST /api/keep_awake`、`POST /api/hid/config`）与板端 Web UI 配置。
- **BLE 广播看门狗 & Wi-Fi 状态机**：
  - 断连立即重启广播，主循环每 5s 自检确保广播不掉线。
  - STA 尝试连路由器采用 3 次断开 / 12s 退避保护，失败后自动拉起无冲突网段的兜底 SoftAP（`192.168.144.1/24`）并每 60s 低频后台重连一次。

### 2.2 感知层（`vision/` — “眼”）
- **Android**：优先调用 `adb exec-out screencap -p` 无损抓取帧缓冲。
- **Windows 投屏窗口**：支持 `UxPlay`、`scrcpy`、`AirServer`、`LonelyScreen`、`LetsView` 等主流窗口，采用 `PrintWindow`（`PW_CLIENTONLY | PW_RENDERFULLCONTENT`）优先捕获客户区并带 `ImageGrab` 兜底。
- **黑边自动裁切（`crop_black_borders`）**：基于图像行列 95 分位数亮度过滤投屏黑边（letterbox），使截图尺寸直接对齐物理屏幕，确保 AI 计算的归一化坐标 `(0.0..1.0)` 与硬件绝对坐标 `0..32767` 一一对应。
- **解耦长列表连续抓拍原语（`vision/scroll_capture.py`）**：提供通用 `scroll_capture_series(...)` 管线，通过依赖注入回调（`capture_fn`、`swipe_fn`、`sleep_fn`）将抓拍与滑动解耦；按 `top_ignore`/`bottom_ignore`/`right_ignore` 裁掉状态栏、底栏与侧边索引条后对中间内容带做两项视觉校验：
  - **自动触底停机**：连续帧中间带平均绝对差 `<= bottom_diff_threshold` 或归一化相关性 `>= 0.995` 时立即判定触底停机。
  - **重叠率校验与过冲回拉**：通过 `cv2.matchTemplate` 匹配上一帧底部窄带与下一帧上部区域，若重叠率低于 `min_overlap_ratio`（默认 `0.08`）且在 `max_backtracks` 配额内，自动执行一次温和反向回拉滑动并补拍一帧，输出不可变的 `logs/captures/<batch_id>/page_XXX.png` 与结构化 `manifest.json`。

### 2.3 MCP 接口层与分层路由架构（`mcp_server/` + `vision/monitor_server.py`）
- 使用官方 Python `mcp` SDK（兼容 v1 `FastMCP` 与 v2 `MCPServer`）通过 stdio 暴露 28 个工具和标准工作流 Prompt。
- **L1 → L2 → L3 分层执行路由**：
  - **L1（Cloud API / ADB / 直连协议）**：存在后端直连接口或 Android ADB 确定性能力（`android_list_apps`、`android_launch_app`、`android_foreground_app` 等）时优先无 UI 直连执行。
  - **L2（`Cmd+Space` Spotlight + 快捷指令 / 确定性键盘宏）**：在 iOS 打开应用或触发预置快捷指令时，通过确定性原语 `phone_spotlight_run` 一次性完成 `Cmd+Space` → `key_text` → `ENTER`（`ime_commit=True` 时发双回车以提交中文拼音输入法并触发 Top Hit），无需逐轮 VLM 看图翻页。
  - **L3（视觉感知 + 物理 HID）**：进入应用内复杂交互页面后，结合 `capture_screen` / `scroll_capture_series`（“眼”）与 `phone_tap` / `phone_swipe` / `phone_long_press` / `phone_batch`（“手”）闭环执行并校验，再通过 `playbook_learn` 沉淀。
- `capture_screen` 在一次工具调用中同时返回元信息 JSON 与 PNG `Image` 内容块，降低大模型往返开销；`scroll_capture_series` 将整套长列表分页抓拍与过冲校验封装为单次原子工具调用。
- **线程安全平台设置中心（`mcp_server/settings_store.py`）**：通过 `PlatformSettingsStore` 将 `keep_awake`、`hid`、`scroll_capture`、`monitor`、`recovery` 5 组运行参数持久化至 `logs/platform_settings.json`（已写入 `.gitignore`），带严格类型与范围钳位。`phone_tap`、`phone_swipe`、`scroll_capture_series`、`TaskGuard` 缺省自动读取该配置，且当 `keep_awake.auto_on_session=true` 时在 `session_start`/`session_finish` 自动启停板端保活。
- **三级连接恢复与确定性超时保护（`vision/recovery_guard.py` + `vision/headless_airplay.py`）**：
  - **L1 进程自愈**：`headless_airplay.py` 内置 UxPlay 守护重启（退避重启与 5 分钟重启次数上限），并将状态暴露给 `/api/health`。
  - **L2 断点挂起与确认弹窗**：`TaskGuard` 强制执行单步超时（`step_timeout_sec`）、等待超时（`recovery_wait_timeout_sec`）与总任务超时（`task_timeout_sec`）；遇到断流或锁屏时不僵死，通过 `InterventionStore`（`logs/runtime_intervention.json`）在 Web 监控台弹出倒计时确认框（支持继续、延长、拉开镜像面板、立即中止），到期或中止后确定性退出。
  - **L3 目标校验安全重连（“可以不做，不能做错”）**：`attempt_safe_airplay_reconnect` 在蓝牙已加密连接前提下先探活，需要下拉控制中心打开镜像选择器时，默认开启 `require_target_verification=True`——无视觉/OCR 确认匹配 `airplay_target_name` 时绝不盲点列表项，仅停在选择器或给出提示。
- **监控台与专用设置页（`GET /settings`）**：`vision/monitor_server.py` 提供 `/` 监控审计台（含实时健康状态与交互式弹窗）与 `/settings` 暗色配置页，并在 `POST /api/settings`、`POST /api/keep_awake` 严格强制本机回环校验（非本机返回 `403 localhost_only`）。

### 2.4 自学习记忆层（`mcp_server/playbook_store.py` + `playbooks/`）
- **三级分层存储（`builtin` < `plugin` < `local`）**：
  - `playbooks/builtin/`：随源码发布的公共基线模板（只读）。
  - `XIAO_PLAYBOOK_DIRS`（环境变量，按 `os.pathsep` 分隔多个外部插件目录，支持 `.yaml`/`.yml`/`.json`）：以只读 `"plugin"` 作用域动态挂载外部插件 Playbook 包；`playbook_delete` 禁止删除插件文件，`playbook_record_outcome` 仅在内存覆盖层更新统计而不修改外部插件源文件或污染 `local/`。
  - `playbooks/local/`：运行期由 `playbook_learn` / `playbook_record_outcome` 写入的用户个人经验（写入 `.gitignore`，同 `id` 优先级最高）。
- **中英文双模检索 + 反馈触发**：结合触发词子串命中、ASCII 分词、CJK 二元分词与平台/成功率加权；未达到阈值时不强行猜测，返回 `guidance_hint` 促使 AI 先问清用户再沉淀。
