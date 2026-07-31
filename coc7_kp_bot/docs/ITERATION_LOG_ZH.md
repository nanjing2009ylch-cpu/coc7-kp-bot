# 迭代日志（自主需求 -> 实现 -> 测试）

## Round 1: 核心检定增强

### 需求

- 奖励/惩罚骰
- 对抗检定
- 孤注一掷
- 成长标记与成长结算

### 实现

- `engine.py` 新增高级检定逻辑
- `chatbot.py` 新增 `/growth marks`、`/growth`

### 测试

- `test_engine_advanced.py` 扩展
- `test_engine_growth.py` 新增

## Round 2: 战斗与状态深化

### 需求

- 战斗要有可追踪后果，不只是叙事文本

### 实现

- NPC 增加 `hit_points`
- 战斗命中伤害/失败反制/失去行动能力/濒死

### 测试

- `test_engine_combat.py` 新增

## Round 3: SAN 生命周期完善

### 需求

- 支持按天统计 SAN 风险
- 触发不定性疯狂
- 跨天重置机制

### 实现

- `SessionState` 增加 `day_count/san_loss_today/san_day_start`
- 新增 `next_day`、`build_risk_report`
- `/day`、`/nextday`、`/risk`
- 孤注一掷失败追加后果（SAN-1 + Doom+1）

### 测试

- `test_engine_sanity.py` 新增

## Round 4: 工程化与上线准备

### 需求

- 可部署、可排障、可验收

### 实现

- `requirements.txt`
- `Dockerfile`
- `scripts_smoke_test.py`
- `/doctor` 运行诊断
- `lint_module` + `/module lint`
- `MultiGroupRuntime`（群会话隔离）

### 测试

- `test_group_runtime.py` 新增
- `test_module_lint.py` 新增
- 全量回归 + smoke

## Round 5: 推进停滞治理

### 需求

- 玩家可能不知道剧情未推进，容易在同地点反复空转。
- 需要清晰的停滞判定、分级提示、可关闭提示、长停滞保底推进。

### 实现

- `SessionState` 增加停滞治理字段：
- 连续停滞计数
- 同地点停留计数
- 同技能失败连击
- 提示触发计数与 Doom 窗口
- 引擎增加“推进状态”输出（推进/停滞）。
- 分级提示 L1-L4，L4 支持代价换推进（保底推进）。
- 命令新增：`/hint`、`/hint on`、`/hint off`。
- 停滞风险纳入 `/risk` 诊断。

### 测试

- `test_engine_guidance.py` 新增并覆盖停滞提示与保底推进。
- `test_chatbot.py` 扩展提示命令测试。
- 全量单测与 smoke 全通过。

## Round 6: Web 前端控制台

### 需求

- 提供图形化操作，不依赖纯命令行。
- 支持上传模组/角色卡并直接执行核心功能。

### 实现

- 新增 `webui_server.py`（内置 ThreadingHTTPServer）。
- 新增 `webui/` 前端界面（`index.html/app.css/app.js`）。
- 提供 API：
- `/api/state`
- `/api/command`
- `/api/module/import`
- `/api/card/import`
- `/api/rulekb/import`

### 测试

- 新增 `test_webui_server.py`。
- 回归测试与 smoke 保持通过。

## Round 7: 叙事事实门控

### 需求

- AI 偶尔会把玩家尚未执行的动作写成已经完成。
- 检定失败时，AI 不得描述对应行动成功。
- 后台尚未登记的线索不能被 AI 当作已发现事实告诉玩家。
- 玩家频道不能泄露地点 ID、节点 ID 或内部 Flag。

### 实现

- `KPContext` 增加本回合权威结果账本，向 AI 明确物理移动、检定成败和新线索边界。
- 引擎增加叙事事实门控，发现矛盾时回退到同一状态下的本地叙事，并将拦截原因写入 GM 遥测。
- 玩家频道清洗内部地点/节点标识和 `clue:`、`doom_` 等内部 Flag；控制台仍保留完整结构化状态。

### 测试

- 新增未移动抵达、失败检定成功宣称、未发现线索宣称、内部标识泄露四类回归用例。
- 当前基线：69 项单元测试通过，smoke test 通过。

## Round 8: 原作 PDF 对齐

### 需求

- 《疯狂的艺术》必须以用户提供的原作 PDF 为剧情事实来源。
- 开场已知信息、地点、NPC、线索和结局不能由 AI 自行补写。

### 实现

- 模组新增 `source_reference`、`initial_clue_ids` 和原作页码映射。
- 新增 `build_initial_briefing()` 与 `/briefing`，开场线索从状态层登记并可重复查看。
- 补入斯特兰德大街谋杀现场、阁楼十三具尸体、迈克尔、狄更斯夫人、斯科特夫人、威尔逊探长、秘书和窃贼等原作实体。
- 修正柯瑞顿毛皮线索、巴恩斯剪报的地址表述、扶手椅血迹 SAN、魂雕 SAN 和原作允许的林肯郡误路线。
- 新增 `docs/MAD_ART_SOURCE_AUDIT_ZH.md` 记录原文页码、修正项和剩余差距。

### 测试

- 模组质量门禁通过：15 个地点、10 个剧情节点、14 个 NPC、14 条线索。
- 当前基线：76 项单元测试通过，smoke test 通过。
