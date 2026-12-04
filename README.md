# XIAO ESP32S3 Plus Phone Agent (`xiao-esp32s3-phone-agent`)

AI 驱动手机自动化控制硬件平台：基于 **Seeed Studio XIAO ESP32S3 Plus**（8MB OPI PSRAM + 16MB Flash）打造高可靠 **3 槽位 BLE 复合键鼠 + Wi-Fi Web 控制台 / REST API + BLE GATT 配网桥接**，配合桌面端 GUI/CLI 与 Android 配套 App，为 **Claude / Codex / Gemini** 提供跨 **iOS & Android** 的通用物理执行能力（“手”）。

---

## 核心特性

- **ESP32-S3 Plus 固件（`firmware/`）**
  - **BLE 复合 HID（NimBLE 2.6.0）**：同时模拟标准键盘 + 相对鼠标（含滚轮/拖拽/组合键），支持 `Slot 1 / 2 / 3` 独立随机静态 MAC 地址与名称（`XIAO-HID-S1` ~ `S3`），一键切换控制目标手机/电脑，避免多设备抢连。
  - **BLE 广播看门狗**：断开连接或空闲未连接时自动确保广播在线。
  - **Wi-Fi 配网 + AP 兜底**：支持 STA 连接路由器（带断开退避与原因码诊断，及 `http://xiao-hid.local` mDNS）；未配网或户外无路由器时自动拉起热点 `XIAO-S3-Setup`（默认密码 `12345678`，固定网关 `192.168.144.1`）。
  - **板载 Web 控制台 & REST API**：内置自适应单页控制台（`/`）以及 `/api/status`、`/api/wifi/*`、`/api/ble/*`、`/api/hid/*`、`/api/cmd` 接口。
  - **固定硬件串口（USB-Serial/JTAG）**：JSON-line 协议实时控制与自检。
- **PC 桌面工具与 CLI（`host/`）**
  - `xiao_desktop_gui.py` / `launch_gui.bat`：PySide6 桌面控制台（支持 BLE 无线 / 局域网 HTTP / USB 串口三通道、触控板、Wi-Fi 配网、槽位管理）。
  - `xiao_ble_cli.py`：跨蓝牙 BLE GATT & 局域网 HTTP 的命令行控制器。
  - `xiao_client.py` / `test_ble_web.py`：串口客户端与端到端自动化自检脚本。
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

### 3. 启动桌面端 GUI 或 Android App
- **PC 桌面端**：运行 `host/launch_gui.bat`（或 `python host/xiao_desktop_gui.py`）
- **Android 端**：在 `android-app/` 配置 `local.properties`（`sdk.dir=...`）后执行 `gradle assembleDebug`

---

## HTTP API 速览

- `GET /api/status`：获取固件版本、芯片温度、PSRAM、Wi-Fi/AP IP、BLE 连接与 3 槽位状态
- `GET /api/wifi/scan`：扫描附近 2.4GHz Wi-Fi
- `POST /api/wifi/connect`：`{"ssid":"...","password":"..."}`
- `POST /api/ble/slot`：`{"slot":1}`（切换并重启至指定槽位）
- `POST /api/hid/mouse/move`：`{"dx":80,"dy":40,"wheel":0}`
- `POST /api/hid/mouse/click`：`{"button":"left","count":1}`
- `POST /api/hid/mouse/drag`：`{"dx":0,"dy":-200,"steps":12}`
- `POST /api/hid/key/text`：`{"text":"Hello"}`
- `POST /api/hid/key/tap`：`{"key":"ENTER","mods":["CMD"]}`
- `POST /api/hid/batch`：批量执行多步动作与 `wait`

---

## 研发路线（Roadmap）

1. **Track 1 — “手”执行增强**：吸收绝对坐标 HID / iOS 指针校准（`tap(x%, y%)`、`swipe(x1%,y1%, x2%,y2%)`）提升精准点击能力。
2. **Track 2 — “眼”屏幕感知**：集成 PC 端 `UxPlay`（iPhone AirPlay 抓帧）与 `scrcpy/adb`（Android 抓帧）。
3. **MCP Server 统一接入**：封装标准 MCP 工具提供给 Claude / Codex / Gemini，实现自然语言驱动真机闭环。

---

## 协作工作流规范

- **禁止直接向 `main` 分支推送代码**；所有功能迭代、修复与文档更新均需在独立分支开发，并通过 **Pull Request** 审核合并进入 `main`。
