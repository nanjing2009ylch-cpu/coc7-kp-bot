# 小白使用说明（从零到开团）

## 1. 你需要准备什么

- Python 3.11+
- 项目目录：`D:\Documents\跑团\coc7_kp_bot`
- 可选：CoC7 规则书 PDF（用于规则检索）

## 2. 首次安装

```powershell
cd D:\Documents\跑团\coc7_kp_bot
python -m pip install -r requirements.txt
```

## 3. 启动机器人

```powershell
cd D:\Documents\跑团
python -m coc7_kp_bot
```

如果你更喜欢网页操作，也可以启动 Web 控制台：

```powershell
cd D:\Documents\跑团
python -m coc7_kp_bot.webui_server
```

然后浏览器访问：`http://127.0.0.1:8765`

## 4. 最快可运行流程

```text
/module load D:\Documents\跑团\coc7_kp_bot\samples\haunted_manor_module.json
/module lint D:\Documents\跑团\coc7_kp_bot\samples\haunted_manor_module.json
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
/save D:\Documents\跑团\coc7_kp_bot\data\demo_session.json
/report markdown D:\Documents\跑团\coc7_kp_bot\data\demo_report.md
```

## 5. 常用命令速查

- `/help` 查看全部命令
- `/doctor` 运行诊断
- `/module load <path>` 加载模组
- `/module lint <path>` 模组质检
- `/module quality <path>` 模组质量门禁（阻断错误、展示可达性和内容规模）
- `/player import <id> <path>` 导入角色卡
- `/action <id> <text>` 执行行动
- `/state` 查看完整状态 JSON
- `/risk <id>` 查看风险诊断
- `/hint [on|off]` 查看或切换停滞提示系统
- `/failforward <on|off>` 开关“付出代价换线索”的 L4 保底推进
- `/day` 查看当前天数
- `/nextday` 进入下一天（重置日 SAN 损失）
- `/growth marks <id>` 查看成长标记
- `/growth <id>` 结算技能成长
- `/save <path>` 保存会话
- `/load <path>` 读取会话
- `/report <json|markdown> <path>` 导出结构化战报

## 6. 行动文本模板

- 技能检定：`[技能:侦查]`
- 幸运补点：`[幸运:20]`
- 奖励骰：`[奖励骰:1]`
- 惩罚骰：`[惩罚骰:1]`
- 对抗检定：`[对抗:管家话术=60]`
- 孤注一掷：`[孤注一掷]`
- 移动地点：`[前往:main_library]`

## 7. 规则书导入（可选）

```powershell
python D:\Documents\跑团\coc7_kp_bot\scripts_ingest_rulebook.py ^
  --input D:\Documents\跑团\coc7_kp_bot\data\coc7_rulebook.pdf ^
  --output D:\Documents\跑团\coc7_kp_bot\data\coc7_rulebook_kb.json
```

然后在会话中执行：

```text
/rule load D:\Documents\跑团\coc7_kp_bot\data\coc7_rulebook_kb.json
```

## 8. 常见问题

### 8.1 “该行动不在当前情节节点可执行范围内”

原因：行动不在 `allowed_actions`。  
处理：先用 `/module info` 看当前节点，再按该节点允许动作推进。

### 8.2 命令执行失败 / 路径找不到

原因：路径写错或当前目录不对。  
处理：尽量使用绝对路径；Windows 路径不要漏反斜杠。

### 8.3 玩家感觉剧情没推进

处理：先看每回合的 `【推进状态】`，再执行 `/risk <id>`。  
如需要减少引导，可关闭提示系统：`/hint off`。

### 8.4 QQ 群里谁能改模组或使用 GM 命令？

群运行时和 QQ 桥接都区分普通玩家与群主持人。模组、规则库、存读档、GM、跨天、提示开关和战报导出属于主持人操作；角色创建、行动、个人风险和角色卡查看属于玩家操作。QQ 桥接首次使用时默认将首位操作者设为临时主持人；稳定运营前请在 `MaiBot/plugins/coc7_kp_bridge/config.toml` 的 `admin_user_ids` 填入主持人的 QQ 用户 ID，并将 `bootstrap_first_user_as_admin` 改为 `false`。

### 8.5 如何启用 AI KP 叙事？

规则判定、状态更新和剧情转场始终由本地引擎执行。配置 OpenAI 兼容接口后，只有叙事文案交由模型生成，模型无法直接改变骰点或会话状态：

```powershell
$env:COC7_KP_AI_ENDPOINT = "https://your-api.example/v1/chat/completions"
$env:COC7_KP_AI_MODEL = "your-model-name"
$env:OPENAI_API_KEY = "your-key"
```

## 9. 自检（推荐每次更新后执行）

```powershell
cd D:\Documents\跑团
python -m unittest discover -s coc7_kp_bot\tests -p "test_*.py"
python coc7_kp_bot\scripts_smoke_test.py
```
