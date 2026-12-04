---
name: xiao-phone-agent
description: >-
  Control physical iPhone (iOS) and Android phones via Seeed Studio XIAO ESP32S3 /
  ESP32S3 Plus BLE Absolute HID + screen capture + self-improving YAML Playbooks.
  Use when the user asks in natural language to inspect, tap, swipe, type on,
  or automate a connected phone, or wants to teach and save repeatable workflows.
---

# XIAO Phone Agent Skill (`xiao-phone-agent`)

用于指导 **Antigravity / Codex / Claude** 通过 **Seeed Studio XIAO ESP32S3 / XIAO ESP32S3 Plus** 物理控制真机（iOS & Android），并在每次交互中沉淀经验、越用越聪明。

## 1. 前置检查

开始执行手机任务前，确认当前通道与画面状态：
- 若已接入 **MCP Server**（`xiao-phone-agent`）：优先调用 `device_status()`（支持 **15 槽位 `1..15` 独立蓝牙身份**，可通过 `switch_ble_slot(1..15)` 或短按板载 **`BOOT (GPIO0)`** 物理按钮切换，长按 4 秒可清绑定）。
  - iPhone：确认蓝牙槽位已连接且手机已开启 **设置 → 辅助功能 → 触控 → 辅助触控（AssistiveTouch）**；若需要视觉确认，确认 AirPlay 投屏窗口（如 `UxPlay`）可见。
  - Android：确认 `adb` 设备在线（`state: device`）及/或对应的蓝牙槽位与投屏窗口就绪。

## 2. 四步自然语言执行闭环

1. **先查记忆与状态**
   - 调用 `playbook_search(query=用户需求, platform="ios"|"android"|"any")` 检索已沉淀经验。
   - 调用 `device_status()` 确认当前蓝牙槽位、BLE 连接、ADB 设备与投屏窗口。
   - 调用 `session_start(request, platform, analysis, plan, playbook_id)` 开启本次请求的审计记录（所有工具操作与截图自动留痕并在 `http://127.0.0.1:8765/` 实时可视化，结束时调用 `session_finish(...)` 生成复盘报告）。
2. **明确决策：能做才执行，不知道就反馈询问**
   - **能做**：命中高/中置信度 Playbook，或可通过 `capture_screen()` 观察界面并用现有工具推导出安全、完整的操作步骤 → 逐步执行，并在关键节点用 `capture_screen()` 验收。
   - **不知道如何做**：若未命中 Playbook 且仅凭当前屏幕与工具无法确定安全、完整的入口或用户偏好（例如不清楚 iPhone 上用户更希望浏览 App 资源库 / 储存空间，还是触发已配好的某条快捷指令热键）→ **禁止盲目乱点！** 清晰告知用户已掌握状态与缺失信息，请用户给出具体操作方式。
3. **沉淀经验（越用越聪明）**
   - 用户给出操作方式，或你自己探索并真机验证成功后，立即调用 `playbook_learn(...)` 保存到本地 `playbooks/local/`（已被 `.gitignore` 忽略，不进公共仓库）。
   - 每次按 Playbook 执行完毕后，调用 `playbook_record_outcome(playbook_id, success, note, new_pitfall)` 更新成功率、置信度与避坑说明。
4. **安全护栏**
   - 涉及**付款、转账、卸载/删除数据、修改密码、对外发送重要消息**的最终提交动作，执行前必须先停下请用户明确确认。

## 3. 坐标系与平台快捷策略

- **归一化坐标 `[0.0, 1.0]`**：左上角 `(0.0, 0.0)`，右下角 `(1.0, 1.0)`；`capture_screen()` 会自动裁掉 AirPlay 黑边，使画面像素比例与 BLE 绝对指针 `0..32767` 直接对齐。
- **Android 优先路径**：
  - 查应用/包名：`android_list_apps(third_party_only=true, keyword=...)`
  - 查前台界面：`android_foreground_app()`
  - 拉起应用：`android_launch_app(package)`
  - 复杂界面点击滑动：`capture_screen(source="android")` + `phone_tap` / `phone_swipe`
- **iPhone 常用效率策略**：
  - 打开任意 App：`phone_key_tap(key="SPACE", mods=["CMD"])` 唤醒 Spotlight → `phone_type_text(...)` → `capture_screen()` 核对 → `phone_key_tap(key="ENTER")`。
  - 返回桌面：`phone_key_tap(key="h", mods=["CMD"])`（或底边上滑 `phone_swipe(0.5, 0.98, 0.5, 0.55)`）。
  - 防惯性原则：`phone_tap` 已内置“先移动指针 → 延时 → 按下/抬起”；滑动一律用平滑 `phone_swipe`。

## 4. 无 MCP 时的 CLI 回退命令

若当前会话未挂载 MCP Server，可通过终端脚本完成同样操作：
- 串口控制：`python host/xiao_client.py info | click-at 0.5 0.5 | swipe 0.5 0.8 0.5 0.2 | tap SPACE --mods CMD`
- BLE / 局域网 HTTP：`python host/xiao_ble_cli.py [--http <IP>] status | click-at 0.5 0.5 | swipe 0.5 0.8 0.5 0.2`
- 抓屏看眼：`python -m vision.screen_capture targets | window --title UxPlay | android`
