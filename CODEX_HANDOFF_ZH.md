# Codex 交接摘要

## 任务目标

完成可落地的 CoC7 群聊跑团机器人：AI 扮演 KP，支持模组和角色卡导入、自由行动、明确技能检定、剧情连续性、QQ 群接入、Web 配置与监控。玩家回复不得暴露节点、Flag、停滞计数、规则依据、遥测或未发现线索。

## 当前状态

- GitHub：`https://github.com/nanjing2009ylch-cpu/coc7-kp-bot`
- 远程主分支：`main`
- 本地开发分支：`codex/blind-run-critical-fixes`，跟踪 `origin/main`
- WebUI：默认 `http://127.0.0.1:8765`；本机曾使用 `8766`
- 自动化测试：源项目 `212/212`，发行包 `212/212`，烟雾测试通过

## 已完成

- CoC7 检定、SAN、战斗、成长、存档和规则知识库
- 模组地点、NPC、线索、节点、转场和终局
- AI KP 叙事守卫、软细节发挥、隐藏信息过滤
- 超过 10 次无推进才提示；当前《疯狂的艺术》不启用灾厄时钟
- 仅明确 `[技能:技能名]` 触发检定
- WebUI 配置、调试、监控与自然语言行动
- QQ 桥接插件、Windows 发行包和安全 `.gitignore`

## 关键决策

- 模组专属调整放在 `samples/mad_art_1922_module.json`，通用连续性与解析修复放引擎。
- AI 可补充符合背景且不影响主线的软细节，不得虚构证据、证词、入口或主线捷径。
- 发现入口与实际跨过入口是两个独立事件。
- 规则书 PDF、规则书提取知识库、API Key、会话、日志和盲测导出不进入 Git。

## 未完成与阻塞

- 旧盲测 `blind_loop_r38_full_terminal_20260730` 在第 293 回合因玩家模型连续 HTTP 429 停止，未到真实终局；评估为 `terminal=false`。
- 本机检查点位于 `coc7_kp_bot/data/exports/`，被 Git 忽略。恢复前先检查是否已有同名测试进程。
- QQ 截图中的 Electron `write EEOF` 来自外部 QQ/NapCat 主进程，不是 Python 引擎；需清理残留 QQ 进程并使用匹配当前 QQ 版本的 NapCat。

## 下一步

1. 改进盲测玩家的 429 退避与断点恢复，避免连续保底后退出。
2. 从检查点或干净新局跑到 `finale_stop_ritual` 或 `finale_cthulhu_spawn`。
3. 验证 `scene_desync_turns == 0`、无隐式检定、无隐藏泄漏、无假入口和错误移动。
4. 终局后再跑一轮干净新游戏，并输出完整 Loop 评估和最终总结。

## 接手命令

```powershell
cd D:\Documents\跑团
git status --short --branch
python -m unittest discover -s coc7_kp_bot\tests -p "test_*.py"
python coc7_kp_bot\scripts_smoke_test.py
```
