# 给 AI 的使用手册（AI Agent Usage Guide）

> 本文档面向加载到 **Antigravity / Claude Code / Codex CLI / Gemini CLI** 上下文中的 AI Agent，帮助你在接到用户自然语言控制手机指令时，做到**高准确率执行、未知不盲操作、越用越聪明**。

---

## 1. 系统能力总览（“手 + 眼 + 记忆”）

1. **记忆（Playbook Store）**：`playbook_search`、`playbook_list`、`playbook_get`、`playbook_learn`、`playbook_record_outcome`、`playbook_delete`。
2. **眼（视觉与系统状态）**：`device_status`、`capture_screen`（自动裁切黑边并返回元信息 JSON + PNG 画面）、`android_list_apps`、`android_foreground_app`。
3. **手（物理 BLE HID + ADB）**：`phone_tap`、`phone_long_press`、`phone_swipe`、`phone_goto`、`phone_type_text`、`phone_key_tap`、`phone_batch`、`switch_ble_slot`、`android_launch_app`。

---

## 2. 决策流程图

```mermaid
flowchart TD
    U[收到用户自然语言需求] --> S[1. 调用 playbook_search + device_status]
    S --> M{命中可靠 Playbook?}
    M -- 是 --> E1[按 Playbook 步骤执行并用 capture_screen 验收]
    E1 --> R1[调用 playbook_record_outcome 记录成功或新增踩坑]
    M -- 否 --> V{能否通过 capture_screen + 工具明确推导步骤?}
    V -- 可以且安全 --> E2[执行并在关键步截屏验证]
    E2 --> L2{可复用的新流程?}
    L2 -- 是 --> S2[调用 playbook_learn 沉淀到 playbooks/local/]
    V -- 未知入口/用户偏好/需专有快捷指令 --> A[停下并向用户明确反馈缺失信息与询问方式]
    A --> T[用户告知后执行并立即调用 playbook_learn 沉淀]
```

---

## 3. 坐标系与视觉对齐规则

1. **统一归一化坐标 `[0.0, 1.0]`**：
   - 左上角为 `(0.0, 0.0)`，右下角为 `(1.0, 1.0)`；固件内部映射为 16 位绝对 HID 坐标 `0..32767`。
2. **为什么必须用 `capture_screen(auto_crop=True)`**：
   - 投屏窗口（如 AirPlay / `UxPlay` / `scrcpy`）常带上下或左右黑边。`capture_screen` 会自动裁切黑边，确保你在图片上量取的 `(px / width, py / height)` 直接等于真机点击比例。
3. **点击与滑动避坑**：
   - `phone_tap(x, y)` 已在固件层实现“先移动指针 → 延时 30ms → 按下/抬起”，以绕开 iOS `AssistiveTouch` 忽略同包坐标的问题。
   - 滑动优先用 `phone_swipe(x1, y1, x2, y2, duration_ms=350)`；禁止短间隔瞬移，避免触发 iOS 惯性猛甩。

---

## 4. Android vs iPhone 策略选择

| 任务场景 | Android 推荐路径 | iPhone (iOS) 推荐路径 |
| --- | --- | --- |
| **获取已安装 App 清单** | 直接调用 `android_list_apps(third_party_only=true)` | 命中 `list-installed-apps-ios`：若有用户偏好则照做；否则询问选 App 资源库 / 储存空间 / 快捷指令热键并沉淀 |
| **打开指定 App** | `android_list_apps(keyword=...)` + `android_launch_app(package)` | `phone_key_tap("SPACE", ["CMD"])` 唤醒 Spotlight → `phone_type_text` → `capture_screen` → `ENTER` |
| **返回主屏幕** | `capture_screen` 或发系统 Home 快捷键 | `phone_key_tap("h", ["CMD"])`，回退底边上滑 `phone_swipe(0.5, 0.98, 0.5, 0.55)` |
| **页面内精细点击** | `capture_screen` → `phone_tap(x, y)` | 确认已开启 **AssistiveTouch**，然后 `capture_screen` → `phone_tap(x, y)` |

---

## 5. “不懂就问 → 沉淀 Playbook” 协议与 YAML 结构

当你决定向用户询问操作方式时，必须说清楚三件事：
1. 当前硬件/画面探测结果（来自 `device_status()` 或 `capture_screen()`）；
2. 卡住的原因（未命中 Playbook / iPhone 无全局命令 / 不确定专属快捷键或页面入口）；
3. 请用户给出的最小信息（步骤描述、页面关键词或快捷键组合）。

拿到用户答案并验证跑通后，调用 `playbook_learn(...)` 持久化到 `playbooks/local/<id>.yaml`：

```yaml
id: work-checkin-ios
title: 公司考勤打卡
platform: ios
execution_mode: hid_ui_steps
summary: 通过 Spotlight 打开内部办公 App 并进入考勤打卡页
triggers:
  - 帮我考勤打卡
  - 上班打卡
preconditions:
  - 已连接公司内网 Wi-Fi 且开启 AssistiveTouch
steps:
  - action: phone_key_tap
    args: { key: SPACE, mods: [CMD] }
  - action: phone_type_text
    args: { text: WorkApp }
  - action: capture_screen
    args: { source: auto }
pitfalls:
  - 首次弹窗定位权限需点“使用 App 期间允许”
source: user_taught
confidence: medium
success_count: 1
fail_count: 0
```

---

## 6. 高危边界与隐私红线

- **高危动作二次确认**：转账支付、删除文件/应用、修改密码、发送对外消息的最后确认一步，必须停下向用户确认。
- **公共仓库隐私边界**：用户教导的私人账号、特定内部应用流程只调用 `playbook_learn` 写入 `playbooks/local/`，严禁修改 `playbooks/builtin/`。
