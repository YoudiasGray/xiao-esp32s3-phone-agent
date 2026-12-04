# 安装与部署指南（Installation & Deployment）

本指南涵盖硬件选型、免编译 Release 固件烧录、源码编译、手机配对以及 PC 端抓屏 / MCP Server / 跨端 Skill 部署全流程。

---

## 1. 硬件准备（两款板型对比）

| 板型 | PlatformIO 环境 | Flash / PSRAM | 固件产物名 | 天线提醒 |
| --- | --- | --- | --- | --- |
| **Seeed Studio XIAO ESP32S3**（标准版） | `xiao_esp32s3` | 8MB Flash / 8MB OPI PSRAM | `*-xiao-esp32s3-factory.bin` | 请接好随附 2.4GHz 贴片/IPEX 天线 |
| **Seeed Studio XIAO ESP32S3 Plus** | `xiao_esp32s3_plus` | 16MB Flash / 8MB OPI PSRAM | `*-xiao-esp32s3-plus-factory.bin` | **务必先扣紧 IPEX 外接天线**再测 Wi-Fi/蓝牙信号 |

---

## 2. 烧录 ESP32-S3 固件

### 方案 A：直接烧录 GitHub Release 现成固件（推荐，免装开发环境）

从本仓库 **Releases** 页面下载对应板型的 `*-factory.bin`（已包含 `bootloader`、`partition-table`、`boot_app0` 与应用固件，从 `0x0` 整片烧录即可）：

```bash
pip install esptool

# 1) 标准版 XIAO ESP32S3 (8MB)
python -m esptool --chip esp32s3 --baud 460800 write_flash 0x0 xiao-phone-agent-v1.0.0-xiao-esp32s3-factory.bin

# 2) XIAO ESP32S3 Plus (16MB)
python -m esptool --chip esp32s3 --baud 460800 write_flash 0x0 xiao-phone-agent-v1.0.0-xiao-esp32s3-plus-factory.bin
```

> 也可使用网页端 ESP Web Tool / Espressif Flash Download Tool，将 `*-factory.bin` 烧写地址设为 **`0x0`**。若板卡处于异常端口状态，可按住板子 `BOOT` 键再按一次 `RESET` 进入 ROM 下载模式后烧录。

### 方案 B：从源码使用 PlatformIO 编译烧录

```bash
# 编译标准版 XIAO ESP32S3
pio run -d firmware -e xiao_esp32s3 -t upload

# 编译 XIAO ESP32S3 Plus
pio run -d firmware -e xiao_esp32s3_plus -t upload
```

---

## 3. 手机端蓝牙配对与设置

1. 开发板通电后，默认以 **Slot 1（`XIAO-HID-S1`）** 持续蓝牙广播（共支持 **`Slot 1 ~ 15`** 独立蓝牙名称与 MAC 地址，板载 LED 开机后按 5 进制闪灯提示当前槽位：`长闪 = 槽位÷5`，`短闪 = 槽位%5`）。
2. **用板载物理按键切换槽位（无需打开控制台）**：
   - **短按板载 `BOOT (GPIO0)` 键**（支持 1.2 秒内连按累加多步）：切换到下一槽位并自动重启生效；
   - **长按 4 秒**：清除全部蓝牙配对绑定密钥并快闪 5 下提示。
3. **iPhone（iOS）必做设置**：
   - 打开 `设置 → 蓝牙`，配对并连接当前激活槽位（如 `XIAO-HID-S1`，多台设备可切到 `Slot 2..15`）。
   - 打开 `设置 → 辅助功能 → 触控 → 辅助触控（AssistiveTouch）` 并开启开关（绝对坐标指针移动与点击依赖此开关）。
   - 可选但强烈推荐：打开 `设置 → 辅助功能 → 键盘 → 全键盘控制`，将高频快捷指令绑定键盘热键。
   - **重要提示**：如果你从旧版相对鼠标固件升级到 `v1.0.0+` 绝对坐标固件，iOS 会缓存旧的 HID Report Map，请在蓝牙列表点击 `XIAO-HID-S1` 右侧感叹号选择 **忽略此设备** 后重新配对（或切换至未配对过的 Slot）。
4. **Android**：
   - 蓝牙连接 `XIAO-HID-S*` 即可直接使用鼠标与键盘；若需包名列表与直接起 App 能力，请同时开启开发者选项与 **USB 调试（ADB）**。

---

## 4. Wi-Fi 配网与 Web 控制台（可选）

开发板无已保存 Wi-Fi 或路由器不可达时，会自动拉起兜底热点：
- **热点 SSID**：`XIAO-S3-Setup`（密码：`12345678`）
- **控制台地址**：`http://192.168.144.1/`（已刻意避开常见的 `192.168.4.x` 冲突网段）

也可通过串口、PC BLE GUI（`python host/xiao_desktop_gui.py`）或 Android 配套 App 为芯片配置家庭/办公路由器；联网成功后可通过 `http://xiao-hid.local/` 或局域网 IP 访问 Web 控制台与 REST API。

---

## 5. PC 端屏幕感知、MCP Server 与 Skill 安装

### 5.1 安装 Python 依赖

```bash
pip install -r requirements.txt
```

### 5.2 配置投屏抓帧（“眼”）

参照 [screen_capture_setup.md](screen_capture_setup.md) 配置 Android `adb` / `scrcpy` 或 Windows 无弹窗后台 AirPlay 接收端（`python -m vision.headless_airplay` + `UxPlay` / 桌面投屏窗口），测试：

```bash
# 推荐后台无弹窗 AirPlay 模式
python -m vision.headless_airplay --name XIAO-Phone-Agent

# 查询抓帧通道状态
python -m vision.screen_capture targets
```

### 5.3 接入 MCP Server 到 Claude / Codex / Gemini

详细配置模板见 [mcp_setup.md](mcp_setup.md)，确保 `python -m mcp_server.server` 可正常启动并被宿主 CLI 调用。

### 5.4 一键安装跨端 Skill（Antigravity / Codex / Claude）

本仓库已内置项目级 `.agents/skills/xiao-phone-agent/SKILL.md` 与 `.claude/skills/xiao-phone-agent/SKILL.md`。若希望安装到当前用户的全局目录，在所有工作区复用，运行：

```bash
# 同时安装到 Antigravity (~/.gemini/config/skills)、Codex (~/.codex/skills) 与 Claude (~/.claude/skills)
python scripts/install_skill.py --target all --scope user

# 仅校验 Skill 同步与格式
python scripts/install_skill.py --check
```

---

## 6. 常见问题排查

- **电脑连上 `XIAO-S3-Setup` 后打不开 `192.168.144.1`**：检查本机是否开启了 Proxifier 等全局代理工具，请把 `192.168.144.*; xiao-hid.local` 加入 **Direct（直连）** 规则。
- **`capture_screen` 抓不到 iPhone 画面**：确认投屏窗口未最小化；Windows 下建议使用 `UxPlay` 或其他桌面 AirPlay 窗口接收端并确保窗口可见。
- **Android `android_list_apps` 提示无设备**：运行 `adb devices` 检查手机端是否弹出“允许 USB 调试”授权框。
