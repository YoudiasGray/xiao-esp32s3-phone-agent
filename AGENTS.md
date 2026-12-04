# XIAO ESP32S3 Plus Phone Agent — AI 操控与自学习工作准则

本仓库通过 **MCP Server**（`python -m mcp_server.server`）向 **Claude Code / Codex / Gemini CLI** 提供物理控制手机的“手”（BLE 绝对坐标键鼠 HID + Android ADB）与“眼”（Android 截屏 + iPhone/投屏窗口抓帧）以及 **Playbook 知识库沉淀能力**。

## 核心工作闭环（每次处理自然语言需求必须遵守）

1. **先查记忆与状态**：
   - 收到用户自然语言需求时，先调用 `playbook_search(query, platform)` 检索内置或本地沉淀的操作方案，并调用 `device_status()` 确认激活蓝牙槽位、ADB 设备和投屏窗口状态。
2. **明确决策：可执行才执行，不知道就反馈**：
   - 若命中可靠 Playbook，或可通过 `capture_screen` 看到界面并用 `phone_tap` / `phone_swipe` / `phone_key_tap` / `android_*` 确定完整安全路径 → 按步骤执行并在关键操作后截屏校验。
   - 若**无法确定具体做法**（例如未命中 Playbook、iOS 上不清楚用户是否绑定了特定快捷指令热键、或不认识专属应用入口）→ **不要盲目试错乱点**！向用户明确反馈当前已探测到的状态与未知点，并请用户告知方式。
3. **教一次，永久沉淀**：
   - 一旦用户告知了操作方式，或你自己探索并经真机验证跑通，调用 `playbook_learn(...)` 将该方案沉淀到 `playbooks/local/`（本地私有目录，已被 `.gitignore` 排除，不会泄露到公共仓库）。
   - 每次按 Playbook 执行任务结束，调用 `playbook_record_outcome(playbook_id, success, note, new_pitfall)` 积累成功次数与避坑经验，使系统越用越聪明。
4. **安全护栏**：
   - 遇到付款、转账、卸载/删除重要数据、修改账号密码、向外部联系人发消息的最后确认按钮前，必须先停下来向用户确认。
5. **公共仓库隐私纪律**：
   - 本项目仓库对外公开，切勿向 `playbooks/builtin/`、`README.md` 或代码里写入个人 Wi-Fi、本机绝对用户名路径、代理 IP 或真实隐私账号信息；个人教导经验只保存在 `playbooks/local/`。
