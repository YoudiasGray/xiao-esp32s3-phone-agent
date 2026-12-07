# MCP Server 接入与“越用越聪明”使用指南

`mcp_server` 将 **Track 1（BLE 绝对坐标键鼠）**、**Track 2（ADB + AirPlay 截屏）** 与 **Playbook 本地经验库** 封装为标准 **Model Context Protocol (MCP)** 服务，让 **Claude Code / Codex CLI / Gemini CLI** 直接听懂自然语言并操控真机。

---

## 1. 环境准备

```powershell
pip install -r requirements.txt
```

确保：
1. XIAO ESP32S3 Plus 已插在电脑 USB（默认自动识别 `COM7` / VID `0x303A`），或已通过局域网 HTTP / PC BLE 连上。
2. 目标手机已连接激活的蓝牙槽位（iPhone 需开启 **辅助触控 AssistiveTouch**，且若刚从旧固件升级，请先“忽略设备并重新配对”）。
3. iPhone 投屏窗口（如 `UxPlay`）已开启，或 Android 已连接 ADB（详见 [docs/screen_capture_setup.md](screen_capture_setup.md)）。

---

## 2. 在三大 AI CLI 中接入 `xiao-phone-agent`

> 请将下方 `<REPO_PATH>` 替换为你的本地仓库路径（例如 `F:/path/to/seeedstudio-esp32s3plus`），并将 `python` 指向安装了 `mcp` 的 Python 3.12 解释器路径。

### A. Claude Code

命令行一键注册（或写入项目根目录 `.mcp.json`）：

```powershell
claude mcp add xiao-phone-agent --scope user -- python -m mcp_server.server
```

或使用 `.mcp.json`：

```json
{
  "mcpServers": {
    "xiao-phone-agent": {
      "command": "python",
      "args": ["-m", "mcp_server.server"],
      "cwd": "<REPO_PATH>",
      "env": {
        "XIAO_TRANSPORT": "serial"
      }
    }
  }
}
```

### B. Codex CLI（`~/.codex/config.toml`）

```toml
[mcp_servers.xiao-phone-agent]
command = "python"
args = ["-m", "mcp_server.server"]
cwd = "<REPO_PATH>"

[mcp_servers.xiao-phone-agent.env]
XIAO_TRANSPORT = "serial"
```

### C. Gemini CLI（`~/.gemini/settings.json`）

```json
{
  "mcpServers": {
    "xiao-phone-agent": {
      "command": "python",
      "args": ["-m", "mcp_server.server"],
      "cwd": "<REPO_PATH>",
      "env": {
        "XIAO_TRANSPORT": "serial"
      }
    }
  }
}
```

---

## 3. 可选传输环境变量

| 变量名 | 默认值 | 说明 |
| --- | --- | --- |
| `XIAO_TRANSPORT` | `serial` | 控制通道：`serial`（USB 串口最稳）/ `http`（Wi-Fi 局域网）/ `ble`（PC 蓝牙 GATT） |
| `XIAO_PORT` | 自动探测 | 指定串口号，例如 `COM7` |
| `XIAO_HTTP_HOST` | 空 | HTTP 模式下的开发板 IP 或 `xiao-hid.local` |
| `XIAO_HTTP_TOKEN` | 空 | 若板端设置了 API Token，则填在此处 |
| `XIAO_BLE_TARGET` | 自动扫描 `XIAO-HID*` | BLE 模式下指定目标设备名或 MAC |
| `XIAO_PLAYBOOKS_LOCAL_DIR` | `playbooks/local` | 自定义本地自学习 Playbook 存储目录 |
| `XIAO_PLAYBOOK_DIRS` | 空 | 挂载外部只读插件 Playbook 目录列表（按系统 `os.pathsep` 分隔，Windows 为 `;`、Linux/macOS 为 `:`，支持 `.yaml`/`.yml`/`.json`） |
| `XIAO_CAPTURE_DIR` | `logs/captures` | `scroll_capture_series` 长列表分页抓拍输出根目录 |
| `XIAO_SETTINGS_PATH` | `logs/platform_settings.json` | 平台运行参数（Keep-Awake / HID 默认值 / 抓拍 / 监控台）JSON 持久化路径 |

---

## 4. 自然语言闭环实战：“不懂就问 → 教一次 → 越用越聪明”

1. **直接命中已有能力（如“获取当前已安装 app 清单”）**
   - AI 先调用 `playbook_search` 与 `device_status`：
     - 如果是 **Android**：命中内置方案 `list-installed-apps-android`，直接调用 `android_list_apps(third_party_only=true)` 一秒返回精确包名列表。
     - 如果是 **iPhone**：命中 `list-installed-apps-ios`，但若系统没有预置用户偏好的快捷指令热键，AI 会先向你确认“用 App 资源库浏览 / 设置储存空间 / 还是你设好的快捷指令？”，你回答后 AI 调用 `playbook_learn` 把你的偏好永久记住。
2. **遇到未知指令（如“帮我在某个内部办公 App 里打卡”）**
   - `playbook_search` 返回 `matched: false` 及引导提示，AI 不会瞎点屏幕，而是反馈：**“当前知识库没有该操作经验，且屏幕上看不到入口，请告诉我具体步骤或快捷键。”**
3. **用户教导并持久化沉淀**
   - 你只需要口头回复一遍步骤（例如：“先切到第 2 屏右下角公司 App，点工作台，再点考勤打卡”）。
   - AI 会调用 `playbook_learn` 在 `playbooks/local/` 生成一条专属 YAML Playbook，立即执行并用 `capture_screen` 校验，再通过 `playbook_record_outcome` 累加成功次数与避坑提示。
   - 个人习惯保存在本地 `playbooks/local/*.yaml`（已加入 `.gitignore`，不会提交到公共仓库）。
