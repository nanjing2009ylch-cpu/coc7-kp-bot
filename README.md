# CoC7 AI KP Group Bot

面向 QQ 群聊跑团的 CoC7 AI 主持人。项目将确定性的规则、模组状态和角色状态交给本地引擎管理，AI 仅负责受约束的叙事与角色演绎。

## 功能

- CoC7 角色卡、技能检定、SAN、战斗、成长和存档
- JSON 模组、地点、NPC、线索、剧情节点与终局
- 自然语言行动和明确 `[技能:技能名]` 检定
- AI KP 叙事守卫与模组世界观约束
- Web 配置、调试和状态监控页面
- QQ 群桥接插件及 Windows 发行包
- 源码 `245` 项、发行包 `244` 项自动化测试和烟雾测试

## 快速开始

Windows 用户直接双击根目录的 `一键启动跑团机器人.cmd`，浏览器会自动打开 `http://127.0.0.1:8765`。网页按 1-4 步完成 AI 配置、模组加载、角色绑定和自然语言行动，不需要输入机器人命令。详细步骤见 `零命令使用指南.md`。

## 测试

```powershell
python -m unittest discover -s coc7_kp_bot\tests -p "test_*.py"
python coc7_kp_bot\scripts_smoke_test.py
```

## 目录

- `coc7_kp_bot/`：主源码、WebUI、测试、文档和示例模组
- `CoC7_KP_Bot_发行包/`：Windows 独立发行目录和 QQ 桥接插件
- `CODEX_HANDOFF_ZH.md`：后续 Codex 对话的交接状态

仓库不提供规则书原文或其提取知识库。请用自己有权使用的规则书，通过 WebUI 或 `scripts_ingest_rulebook.py` 在本地导入。不要提交 API Key、规则书 PDF、会话存档、日志或测试导出。详细操作见 `coc7_kp_bot/docs/GETTING_STARTED_ZH.md`。
