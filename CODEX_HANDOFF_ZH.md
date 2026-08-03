# Codex 交接摘要

## 任务目标

完成可落地的 CoC7 群聊跑团机器人：AI 扮演 KP，支持模组和角色卡导入、自由行动、明确技能检定、剧情连续性、QQ 群接入、Web 配置与监控。玩家回复不得暴露节点、Flag、停滞计数、规则依据、遥测或未发现线索。

## 当前状态

- GitHub：`https://github.com/nanjing2009ylch-cpu/coc7-kp-bot`
- 远程主分支：`main`
- 本地开发分支：`codex/blind-run-critical-fixes`，跟踪 `origin/main`
- 最新提交：`d06941f`，已推送到远程同名分支；PR：`https://github.com/nanjing2009ylch-cpu/coc7-kp-bot/pull/new/codex/blind-run-critical-fixes`
- WebUI：默认 `http://127.0.0.1:8765`；本机曾使用 `8766`
- 自动化测试：源码 `245/245`，发行包 `244/244`，两侧烟雾测试通过；发行包少 1 项开发侧 AI 配置回归，不影响运行时

## 已完成

- CoC7 检定、SAN、战斗、成长、存档和规则知识库
- 模组地点、NPC、线索、节点、转场和终局
- AI KP 叙事守卫、软细节发挥、隐藏信息过滤
- 盲测玩家输入白名单：仅公开角色卡字段和 `kp/player` 可见对话，运行时丢弃遥测、GM、模块和其他消息元数据
- 超过 10 次无推进才提示；当前《疯狂的艺术》不启用灾厄时钟
- 仅明确 `[技能:技能名]` 触发检定
- WebUI 配置、调试、监控与自然语言行动
- QQ 桥接插件、Windows 发行包和安全 `.gitignore`
- 入口文案修复：已授权进入当前地点时不再先显示“没有前往新的地点”，保留真正重复移动和失败入侵提示。
- 盲测脚本增加中断/异常收束：检查点会标记 `completed/failed/interrupted` 并记录原因。

## 关键决策

- 模组专属调整放在 `samples/mad_art_1922_module.json`，通用连续性与解析修复放引擎。
- AI 可补充符合背景且不影响主线的软细节，不得虚构证据、证词、入口或主线捷径。
- 发现入口与实际跨过入口是两个独立事件。
- AI 玩家测试不读取模组对象；`BlindPlayerAgent.build_player_visible_context` 是唯一输入边界，并有隐藏哨兵回归测试。
- r47 真实盲测只把公开角色卡和 KP/玩家对话交给玩家 Agent；20 回合内 0 次隐式检定、0 次场景失配、0 次路线阻断、0 次保底行动，推进 5 个节点并登记 5 条线索。
- 规则书 PDF、规则书提取知识库、API Key、会话、日志和盲测导出不进入 Git。

## 未完成与阻塞

- 旧盲测 `blind_loop_r38_full_terminal_20260730` 在第 293 回合因玩家模型连续 HTTP 429 停止，未到真实终局；评估为 `terminal=false`。
- 新盲测 `blind_boundary_audit_r44_20260803` 从干净开局运行 18 回合，专门验证玩家输入边界，未到终局；r44 还暴露了模组到场文案和住宅布局线索的提前泄漏，已在模组 JSON 中修复。
- `blind_loop_r47_clean_public_20260803` 从干净开局运行到第 20 回合并进入林间小屋一层，按用户要求中止，`terminal=false`；阶段评估已写入 `data/exports/`，不能当作完整终局记录。
- 本机检查点位于 `coc7_kp_bot/data/exports/`，被 Git 忽略。恢复前先检查是否已有同名测试进程。
- QQ 截图中的 Electron `write EEOF` 来自外部 QQ/NapCat 主进程，不是 Python 引擎；需清理残留 QQ 进程并使用匹配当前 QQ 版本的 NapCat。

## 下一步

1. 若要继续完整终局盲测，使用新的 `run-name` 从零开局；不要把 r47 的 `.partial.json` 当作终局。
2. 重启已运行的 WebUI 后，入口文案修复才会加载；默认地址仍为 `http://127.0.0.1:8765`。
3. 收尾版压缩包已生成：`CoC7_KP_Bot_发行包_最终版_20260803.zip`；其中不含配置密钥、上传记录、缓存和日志。

## 接手命令

```powershell
cd D:\Documents\跑团ai主持人
git status --short --branch
python -m unittest discover -s coc7_kp_bot\tests -p "test_*.py"
python coc7_kp_bot\scripts_smoke_test.py
```
