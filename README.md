# XIAO ESP32S3 Plus Phone Agent (`xiao-esp32s3-phone-agent`)

AI 驱动手机自动化控制硬件平台：基于 **Seeed Studio XIAO ESP32S3 Plus**（8MB OPI PSRAM + 16MB Flash）打造高可靠 **3 槽位 BLE 复合键鼠 + Wi-Fi Web 控制台 / REST API + BLE GATT 配网桥接**，配合桌面端 GUI/CLI 与 Android 配套 App，为 **Claude / Codex / Gemini** 提供跨 **iOS & Android** 的通用物理执行能力（“手”）。

---

## 核心特性

- **ESP32-S3 Plus 固件（`firmware/`）**
  - **BLE 复合 HID（NimBLE 2.6.0）**：同时模拟标准键盘 + **绝对坐标鼠标（`0..32767` / 归一化 `0.0..1.0`）**，兼容 iOS 辅助触控（`AssistiveTouch`）与 Android 指针操作，内置平滑滑动防误触惯性、相对移动兼容与 `Slot 1 / 2 / 3` 独立随机静态 MAC 地址（`XIAO-HID-S1` ~ `S3`）。
  - **BLE 广播看门狗**：断开连接或空闲未连接时自动确保广播在线。
  - **Wi-Fi 配网 + AP 兜底**：支持 STA 连接路由器（带断开退避与原因码诊断，及 `http://xiao-hid.local` mDNS）；未配网或户外无路由器时自动拉起热点 `XIAO-S3-Setup`（默认密码 `12345678`，固定网关 `192.168.144.1`）。
  - **板载 Web 控制台 & REST API**：内置自适应单页控制台（`/`）以及 `/api/status`、`/api/wifi/*`、`/api/ble/*`、`/api/hid/*`、`/api/cmd` 接口。
  - **固定硬件串口（USB-Serial/JTAG）**：JSON-line 协议实时控制与自检。
- **PC 桌面工具与 CLI（`host/`）**
  - `xiao_desktop_gui.py` / `launch_gui.bat`：PySide6 桌面控制台（支持 BLE 无线 / 局域网 HTTP / USB 串口三通道、触控板、Wi-Fi 配网、槽位管理）。
  - `xiao_ble_cli.py`：跨蓝牙 BLE GATT & 局域网 HTTP 的命令行控制器。
  - `xiao_client.py` / `test_ble_web.py`：串口客户端与端到端自动化自检脚本。
- **PC 端屏幕感知（`vision/`）**
  - `screen_capture.py`：支持 Android ADB 直接截屏（`adb exec-out screencap -p`）与 Windows 投屏窗口抓取（`UxPlay` / `scrcpy` / `AirServer` / `LonelyScreen` 等），内置黑边自动裁切，使画面精确对齐 BLE 绝对坐标（`0.0..1.0`）。
  - 详细配置见 [docs/screen_capture_setup.md](docs/screen_capture_setup.md)。
- **AI 统一 MCP Server & 自学习经验库（`mcp_server/` + `playbooks/`）**
  - `python -m mcp_server.server`：面向 **Claude Code / Codex / Gemini** 提供 19 个标准 MCP 工具与工作流 Prompt（`phone_agent_workflow`），串联“手 / 眼 / ADB / Playbook 沉淀”闭环。
  - **越用越聪明机制**：遇到未知自然语言任务时主动反馈询问方式，待用户教导或执行验证通过后通过 `playbook_learn` / `playbook_record_outcome` 自动持久化到本地 `playbooks/local/`（已在 `.gitignore` 中隐私隔离）。
  - 行为规范见 [AGENTS.md](AGENTS.md)，三大 CLI 接入说明见 [docs/mcp_setup.md](docs/mcp_setup.md)。
- **Android 配套配置端 App（`android-app/`）**
  - 专为无 PC 户外/充电宝场景设计：通过 BLE GATT 连接芯片完成 Wi-Fi 搜索配网、查看局域网 IP、跳转 Web 控制台、切换槽位以及触控板键鼠验证（带定制三角互联芯片图标与编译版本号展示）。

---

## 目录结构

```text
├── firmware/                  # PlatformIO (pioarduino Arduino Core 3.x) ESP32-S3 固件
│   ├── platformio.ini
│   └── src/
│       ├── main.cpp           # BLE HID + GATT Config + Wi-Fi/mDNS + WebServer
│       └── web_ui.h           # 板载中文 Web 控制台
├── host/                      # PC 端 Python 控制器与自检脚本
│   ├── xiao_desktop_gui.py    # PySide6 桌面 GUI 控制台
│   ├── xiao_ble_cli.py        # BLE GATT / HTTP CLI
│   ├── xiao_client.py         # USB 串口 JSON-line 客户端
│   ├── test_ble_web.py        # 串口 + PC 蓝牙空口端到端验证
│   └── launch_gui.bat
├── vision/                    # PC 端屏幕感知（ADB + AirPlay/投屏窗口抓取与黑边裁切）
│   ├── __init__.py
│   ├── screen_capture.py
│   └── test_screen_capture.py
├── mcp_server/                # 面向 Claude / Codex / Gemini 的统一 MCP Server
│   ├── __init__.py
│   ├── server.py
│   ├── playbook_store.py      # 中文/英文 Playbook 检索、沉淀与置信度反馈引擎
│   ├── transport.py           # Serial / HTTP / BLE 多通道传输桥接
│   ├── android_tools.py       # ADB 已安装应用、前台包名与启动工具
│   └── test_mcp_server.py
├── playbooks/
│   ├── builtin/               # 公共基线 Playbook 模板
│   └── local/                 # 用户本地沉淀的私人 Playbook（.gitignore 隔离）
├── docs/
│   ├── mcp_setup.md           # Claude / Codex / Gemini MCP 接入与自学习指南
│   └── screen_capture_setup.md # iPhone AirPlay (UxPlay) & Android 投屏抓帧配置指南
├── AGENTS.md                  # AI 自然语言执行与不懂就问自学习行为准则
├── requirements.txt
├── android-app/               # Kotlin Android 配套配置 App
│   ├── tools/generate_icon.py
│   └── app/
└── diagnostics/               # 免烧录硬件 ROM/eFuse/Flash 只读诊断脚本
    └── verify_device.py
```

---

## 快速开始

### 1. 编译烧录固件
```powershell
pio run -d firmware -t upload
```

### 2. 运行端到端自检（串口 + PC 蓝牙）
```powershell
python host/test_ble_web.py
```

### 3. 启动桌面端 GUI、屏幕采集或 Android App
- **PC 桌面端**：运行 `host/launch_gui.bat`（或 `python host/xiao_desktop_gui.py`）
- **屏幕采集（“眼”）**：
  ```powershell
  python -m vision.screen_capture targets
  python -m vision.screen_capture window --title UxPlay
  python -m vision.screen_capture android
  ```
- **MCP Server（Claude / Codex / Gemini 接入）**：
  ```powershell
  pip install -r requirements.txt
  python -m mcp_server.server
  ```
  完整接入配置见 [docs/mcp_setup.md](docs/mcp_setup.md)。
- **Android 端**：在 `android-app/` 配置 `local.properties`（`sdk.dir=...`）后执行 `gradle assembleDebug`

---

## HTTP API 速览

- `GET /api/status`：获取固件版本、芯片温度、PSRAM、Wi-Fi/AP IP、BLE 连接与 3 槽位状态
- `GET /api/wifi/scan`：扫描附近 2.4GHz Wi-Fi
- `POST /api/wifi/connect`：`{"ssid":"...","password":"..."}`
- `POST /api/ble/slot`：`{"slot":1}`（切换并重启至指定槽位）
- `POST /api/hid/mouse/move`：`{"dx":80,"dy":40,"wheel":0}`
- `POST /api/hid/mouse/goto`：`{"x":0.5,"y":0.5}`（归一化绝对定位）
- `POST /api/hid/tap`：`{"x":0.5,"y":0.5,"button":"left","count":1}`（兼容 iOS AssistiveTouch 分包移动与按压）
- `POST /api/hid/long_press`：`{"x":0.5,"y":0.5,"ms":700}`
- `POST /api/hid/swipe`：`{"x1":0.5,"y1":0.8,"x2":0.5,"y2":0.2,"duration_ms":350}`
- `POST /api/hid/mouse/click`：`{"button":"left","count":1}`
- `POST /api/hid/mouse/drag`：`{"dx":0,"dy":-200,"steps":12}`
- `POST /api/hid/key/text`：`{"text":"Hello"}`
- `POST /api/hid/key/tap`：`{"key":"ENTER","mods":["CMD"]}`
- `POST /api/hid/batch`：批量执行多步动作与 `wait`

---

## 研发路线（Roadmap）

1. [x] **Track 1 — “手”执行增强**：已合入绝对坐标 BLE HID 指针（`0..32767` / 归一化 `0.0..1.0`）与 `mouse_goto` / `tap` / `long_press` / `swipe`。
2. [x] **Track 2 — “眼”屏幕感知**：已合入 PC 端屏幕采集模块（`vision/screen_capture.py`，支持 Android ADB + Windows 投屏窗口抓取与黑边自动裁切），配置见 `docs/screen_capture_setup.md`。
3. [x] **MCP Server 统一接入**：已合入 `mcp_server/server.py` 与自学习 `PlaybookStore` 记忆沉淀引擎，支持 Claude / Codex / Gemini 自然语言闭环控制。

---

## 致谢（Attribution）

- BLE 绝对坐标指针 HID 报文设计与 iOS `AssistiveTouch` 分离移动/按压及平滑滑动时序参考自 [ESP32 iPhone Agent](https://github.com/onehumanbeing/esp32-iphone-agent) by Henry Yuan（MIT License）。

---

## 协作工作流规范

- **禁止直接向 `main` 分支推送代码**；所有功能迭代、修复与文档更新均需在独立分支开发，并通过 **Pull Request** 审核合并进入 `main`。
