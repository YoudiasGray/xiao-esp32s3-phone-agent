# Claude Code Guide — XIAO Phone Agent

本项目通过 MCP Server（`python -m mcp_server.server`）和 Skill（[`.claude/skills/xiao-phone-agent/SKILL.md`](.claude/skills/xiao-phone-agent/SKILL.md)）让 Claude Code 直接以自然语言物理操控 **iPhone (iOS)** 和 **Android** 真机。

- 请遵循 [AGENTS.md](AGENTS.md) 中的“先查记忆与状态 → 能做才做 / 不懂就问 → 教一次就沉淀 → 高危确认”核心闭环。
- 详细操作手册、坐标系（`0.0..1.0`）、Android vs iOS 决策路径与 Playbook 字段说明见：[docs/ai_usage_guide.md](docs/ai_usage_guide.md)。
- 全部接口定义与 CLI 用法见：[docs/api_reference.md](docs/api_reference.md)。
