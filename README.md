# XIAO ESP32S3 Phone Agent (`xiao-esp32s3-phone-agent`)

AI 驱动跨平台手机物理控制平台：基于 **Seeed Studio XIAO ESP32S3 / XIAO ESP32S3 Plus** 打造高可靠 **15 槽位 BLE 绝对坐标复合键鼠（带板载 `BOOT` 物理切槽） + Wi-Fi Web 控制台 / REST API + PC 投屏/ADB 视觉感知 + 自学习 Playbook MCP Server**，让 **Antigravity / Claude Code / Codex CLI / Gemini CLI** 直接听懂自然语言操控 **iPhone（免越狱）& Android**，并在交互中越用越聪明。

---

## 一、核心亮点

1. **双板型零源码编译可用产物（GitHub Releases 自动发布）**
   - 每次修改 [VERSION](VERSION) 或打 `v*` Tag，GitHub Actions 自动构建并发布两套即刷 `*-factory.bin` 固件：
     - **Seeed Studio XIAO ESP32S3（8MB Flash）**：`xiao-phone-agent-<tag>-xiao-esp32s3-factory.bin`
     - **Seeed Studio XIAO ESP32S3 Plus（16MB Flash）**：`xiao-phone-agent-<tag>-xiao-esp32s3-plus-factory.bin`
2. **ESP32-S3 BLE 绝对坐标“手”（`firmware/`）**
   - BLE 复合 HID：Boot 键盘 + **绝对坐标指针（`0..32767` / 归一化 `0.0..1.0`）**，兼容 iOS **辅助触控（AssistiveTouch）** 分离移动与按压时序、平滑滑动防惯性、`Slot 1..15`（`XIAO-HID-S1`~`S15`）独立蓝牙 MAC、板载 `BOOT (GPIO0)` 物理短按切换/长按清绑定、广播看门狗与 `XIAO-S3-Setup`（`192.168.144.1`）Wi-Fi 兜底控制台。
3. **PC 端屏幕感知“眼”与按需实时监控台（`vision/`）**
   - 支持 **无弹窗后台滚动抓帧**（`headless_airplay.py`：`UxPlay + GStreamer`，零桌面占用）、Android `adb exec-out screencap -p` 与桌面窗口抓取（`screen_capture.py`，内置黑边自动裁切）。
   - **前后台随时切换（`monitor_server.py`）**：默认静默运行在后台；需要排查时打开 `http://127.0.0.1:8765/` 即可看到手机实时画面 + AI 点击/滑动红框标注 + 每一步执行明细，关掉网页即退回后台。
4. **统一 MCP Server、自学习 Playbook 与结构化审计日志（`mcp_server/` + `playbooks/`）**
   - 通过 `python -m mcp_server.server` 暴露 22 个 MCP 工具与 `phone_agent_workflow` Prompt；未命中操作方案时主动向用户反馈并询问，验证后通过 `playbook_learn` 自动沉淀到 `playbooks/local/`。
   - **全链路详细记录**：所有请求、AI 分析与计划、每一步操作参数/耗时/截图与实际结果均自动记录到私有目录 `logs/sessions/`（含 `session.json`、`events.jsonl` 与 Markdown 报告 `report.md`）。
5. **跨端 AI Skill & Android 配套端（`.agents/` / `.claude/` / `android-app/`）**
   - 开箱支持 Antigravity、Codex CLI 与 Claude Code 自动发现 Skill，并提供 `scripts/install_skill.py` 一键安装到用户全局配置。

---

## 二、30 秒快速上手

1. **刷入固件**：在 [GitHub Releases](https://github.com/YoudiasGray/xiao-esp32s3-phone-agent/releases) 下载对应板型的 `*-factory.bin`（`0x0` 一行 `esptool` 烧录），或用 `pio run -d firmware -e xiao_esp32s3_plus -t upload`。
2. **连接手机**：手机蓝牙配对 `XIAO-HID-S1`（iPhone 需打开 **辅助触控 AssistiveTouch**），并开启 AirPlay / ADB（详见 [docs/screen_capture_setup.md](docs/screen_capture_setup.md)）。
3. **装依赖与 Skill**：
   ```bash
   pip install -r requirements.txt
   python scripts/install_skill.py --target all --scope user
   ```
4. **接入 MCP Server**：按 [docs/mcp_setup.md](docs/mcp_setup.md) 将 `python -m mcp_server.server` 加入 Claude Code / Codex / Gemini 配置，直接用自然语言发号施令。

---

## 三、文档导航

| 文档 | 目标读者 | 内容概览 |
| --- | --- | --- |
| [docs/installation.md](docs/installation.md) | 终端用户 / 部署者 | XIAO ESP32S3 与 Plus 固件烧录、手机蓝牙与辅助触控设置、PC 依赖与 Skill 安装排查 |
| [docs/ai_usage_guide.md](docs/ai_usage_guide.md) | **AI Agent 加载用** | 自然语言决策树、归一化坐标系、Android vs iOS 策略、“不懂就问 → 沉淀 Playbook”规范 |
| [AGENTS.md](AGENTS.md) / [CLAUDE.md](CLAUDE.md) / [GEMINI.md](GEMINI.md) | Codex / Claude / Gemini | 仓库根目录自动加载的行为准则入口 |
| [docs/mcp_setup.md](docs/mcp_setup.md) | Claude / Codex / Gemini 用户 | 三大客户端 MCP JSON/TOML 配置模板、环境变量与自然语言实战示例 |
| [docs/screen_capture_setup.md](docs/screen_capture_setup.md) | PC 端投屏配置 | Windows 下 `UxPlay` / 免编译 AirPlay 接收端与 `adb` / `scrcpy` 抓帧配置 |
| [docs/api_reference.md](docs/api_reference.md) | 开发者 / 集成方 | HTTP REST API、串口 & BLE GATT 协议、22 个 MCP 工具定义、监控台接口与 Playbook Schema |
| [docs/architecture.md](docs/architecture.md) | 架构与贡献者 | 整体架构图、15 槽位蓝牙 MAC 隔离、板载按键、Wi-Fi 退避状态机与记忆演化机制 |
| [docs/development.md](docs/development.md) | 贡献者 / 维护者 | PR 分支规范、双板固件编译、`VERSION`/Tag 自动发版机制与隐私自查 |

---

## 四、目录结构

```text
├── .github/workflows/         # ci.yml (PR/Push 检查) & release.yml (自动打包双板固件)
├── .agents/skills/            # Antigravity & Codex 跨端 Skill
├── .claude/skills/            # Claude Code 镜像 Skill
├── VERSION                    # 统一固件版本号（修改并合入 main 即自动发版）
├── firmware/                  # PlatformIO 源码 (xiao_esp32s3 & xiao_esp32s3_plus 双环境)
├── mcp_server/                # 统一 MCP Server、Playbook 自学习引擎、Transport 与 ADB 工具
├── vision/                    # PC 端屏幕感知（ADB + AirPlay/投屏窗口抓帧与黑边自动裁切）
├── host/                      # PC 桌面 PySide6 控制台、串口/BLE/HTTP CLI 与真机自检脚本
├── playbooks/
│   ├── builtin/               # 公共基线 Playbook 模板
│   └── local/                 # 用户本地私人 Playbook（.gitignore 排除）
├── scripts/install_skill.py   # 一键安装/校验 Antigravity / Codex / Claude Skill
├── android-app/               # Kotlin Android 配套配置 App
├── diagnostics/               # 只读芯片 ROM/eFuse/Flash 诊断脚本
└── docs/                      # 安装、AI 指导、MCP、投屏、架构、API 与开发文档
```

---

## 五、开源协议、致谢与规范

- **开源协议**：本项目采用 **[GNU General Public License v3.0 (GPLv3)](LICENSE)** 协议开源。
- **致谢**：BLE 绝对坐标指针 HID 报文设计与 iOS `AssistiveTouch` 分离移动/按压及平滑滑动时序参考自 [ESP32 iPhone Agent](https://github.com/onehumanbeing/esp32-iphone-agent) by Henry Yuan（MIT License）。
- **协作规范**：仓库工作流严格禁止直推 `main`，所有改动需经由独立功能分支与 Pull Request 合并。
