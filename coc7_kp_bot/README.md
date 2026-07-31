# CoC7 Group Chat KP Bot

面向群聊跑团的 CoC7 引擎项目，目标是“模组强约束 + 检定可回放 + 状态可持久化 + 规则可检索”。

## 功能总览

- 模组系统：世界边界、地图、节点、转场、NPC、线索
- 角色系统：角色卡导入/创建
- 检定系统：普通/困难/极难/大成功/大失败
- 高级检定：奖励骰、惩罚骰、对抗检定、孤注一掷、幸运补点
- SAN 系统：恐怖触发、临时疯狂、不定性疯狂（按日累计）
- 战斗后果：命中伤害、失败反制、濒死状态
- 成长系统：成功技能标记 + 成长结算
- 可选时间压力：仅由定制模组通过 `optional_mechanics.doom_clock` 显式启用
- 推进治理：停滞检测、分级提示、保底推进（可开关）
- 状态管理：天数、日 SAN 损失、会话存档/读档
- 规则书导入：txt/pdf -> 可检索知识库
- 运行诊断：`/doctor`、`/risk <player_id>`
- 运营能力：群主持人权限、模组质量门禁、JSON/Markdown 结构化战报
- 多群运行时：`group_runtime.py`（群会话隔离 + 普通消息自动转 `/action`）
- Web 前端控制台：模组/角色卡上传、行动面板、GM 控制、状态看板

定制模组需要时间压力时，可在模组顶层显式声明：

```json
{
  "optional_mechanics": {
    "doom_clock": {
      "enabled": true,
      "max": 6,
      "failed_check_delta": 1,
      "delay_action_delta": 1,
      "decisive_action_delta": -1,
      "threshold_flags": {
        "3": "doom_mid",
        "6": "doom_critical"
      }
    }
  }
}
```

未声明 `optional_mechanics.doom_clock` 时，引擎不会创建、推进或显示灾厄时钟。

## 目录结构

- `engine.py`：核心规则引擎
- `chatbot.py`：命令接口与会话交互
- `models.py`：数据模型
- `rulebook_ingest.py`：规则书导入与检索
- `samples/`：示例模组与角色卡
- `tests/`：自动化测试
- `docs/`：架构、路线图、小白指南
- `group_runtime.py`：多群会话运行时
- `webui_server.py`：WebUI 服务
- `webui/`：前端页面资源

## 快速开始

```powershell
cd D:\Documents\跑团\coc7_kp_bot
python -m pip install -r requirements.txt

cd D:\Documents\跑团
python -m coc7_kp_bot
```

## Web 控制台

```powershell
cd D:\Documents\跑团
python -m coc7_kp_bot.webui_server
```

浏览器打开：`http://127.0.0.1:8765`

运行诊断与配置页：`http://127.0.0.1:8765/debug.html`

WebUI 支持：

- 上传并加载模组 JSON
- 上传并绑定角色卡 JSON（`player_id` 绑定）
- 上传规则知识库 JSON
- 按钮化执行 `/action`、`/gm`、`/hint`、`/day`、`/nextday` 等命令
- 实时查看玩家、NPC、线索、Flags、回合、提示系统状态；定制模组启用时额外显示 Doom
- 会话保存/加载与命令历史查看

推荐命令流程：

```text
/module load D:\Documents\跑团\coc7_kp_bot\samples\haunted_manor_module.json
/module quality D:\Documents\跑团\coc7_kp_bot\samples\haunted_manor_module.json
/player import p1 D:\Documents\跑团\coc7_kp_bot\samples\investigator_linzhou.json
/doctor
/action p1 调查大宅并前往图书馆
/action p1 我侦查书架并打开地板暗门 [技能:侦查][奖励骰:1]
/risk p1
/hint
/hint off
/hint on
/growth marks p1
/growth p1
/day
/nextday
/state
/report markdown D:\Documents\跑团\coc7_kp_bot\data\session_report.md
```

## 命令清单

- `/help`
- `/doctor`
- `/module load <path>`
- `/module lint <path>`
- `/module quality <path>`
- `/module info`
- `/player create <player_id> <name>`
- `/player import <player_id> <card_path>`
- `/player sheet <player_id>`
- `/rule ingest <rulebook_txt_or_pdf>`
- `/rule query <keyword>`
- `/rule tags`
- `/rule topic <tag>`
- `/rule save <kb_json_path>`
- `/rule load <kb_json_path>`
- `/save <session_json_path>`
- `/load <session_json_path>`
- `/gm node <node_id>`
- `/gm flag <flag> [on|off]`
- `/gm npc <npc_id> <status>`
- `/gm note <text>`
- `/gm doom <value>`（仅限显式启用灾厄时钟的定制模组）
- `/hint [on|off]`
- `/failforward <on|off>`
- `/day`
- `/nextday`
- `/risk <player_id>`
- `/growth marks <player_id>`
- `/growth <player_id>`
- `/doom`（仅限显式启用灾厄时钟的定制模组）
- `/report <json|markdown> <output_path>`
- `/action <player_id> <action_text>`
- `/state`

## 规则书导入

```powershell
python D:\Documents\跑团\coc7_kp_bot\scripts_ingest_rulebook.py ^
  --input D:\Documents\跑团\coc7_kp_bot\data\coc7_rulebook.pdf ^
  --output D:\Documents\跑团\coc7_kp_bot\data\coc7_rulebook_kb.json
```

## 测试

```powershell
cd D:\Documents\跑团
python -m unittest discover -s coc7_kp_bot\tests -p "test_*.py"
python coc7_kp_bot\scripts_smoke_test.py
```

## 文档

- 架构说明：`docs/ARCHITECTURE_ZH.md`
- 0到1路线：`docs/ROADMAP_0_TO_1_ZH.md`
- 小白指南：`docs/GETTING_STARTED_ZH.md`
- 迭代日志：`docs/ITERATION_LOG_ZH.md`
