# CoC7 群聊跑团机器人架构说明

## 1. 产品目标

本项目目标是把 CoC7 跑团流程拆成可执行引擎，并通过群聊命令驱动。  
核心要求：

- 剧情必须受模组边界约束。
- KP 叙事必须跟随检定结果与角色状态。
- 状态可持久化，可恢复，可回放。
- 规则书可导入并检索；规则依据仅进入控制台遥测，不向玩家频道暴露。

## 2. 分层架构

### 2.1 接入层（Interface）

- `chatbot.py`
- 负责命令解析、参数校验、错误兜底、文本响应。
- 当前默认是 CLI 命令协议，后续可以接 QQ/Discord/Webhook。

### 2.2 领域层（Domain Engine）

- `engine.py`
- 负责业务规则：
- 节点约束与转场
- 显式技能检定、奖励/惩罚骰、对抗、孤注一掷、幸运点
- SAN、疯狂、成长、战斗后果
- 模组可选机制调度；灾厄时钟仅在模组 JSON 显式声明时启用
- 推进治理（停滞检测、分级提示、保底推进）
- 统一生成结构化状态摘要

### 2.3 模型层（Data Model）

- `models.py`
- 定义会话状态、角色卡、NPC、线索、节点、记录等数据结构。
- `SessionState` 是运行时状态中心，支持序列化保存。
- `continuity_facts` 保存已发生且不可逆的世界状态，防止后续叙事重置现场。

### 2.4 资源层（Content）

- 模组 JSON：`samples/*.json`
- 规则知识库：`data/coc7_rulebook_kb.json`
- 规则导入器：`rulebook_ingest.py`

### 2.5 模组与引擎边界

- 只属于单个模组的角色、地点、别名、线索前置条件、固定日期、尸体数量、特殊物件和剧情连续性约束，必须写入该模组 JSON。
- `engine.py` 只能实现跨模组复用的解释机制，不得出现某个模组的角色名、地点名、物件名或节点前缀。
- `canonical_facts` 保存模组固定事实。
- `location_aliases` 与 `location_node_map` 保存该模组的自然语言地点映射。
- `action_rules` 保存由地点、关键词、检定与 Flag 共同触发的模组行动后果。
- `environment_target_keywords` 声明不会被当作 NPC 结算伤害的场景物件。
- `narrative_constraints` 声明某项连续性事实生效后禁止再次出现的叙述模式。
- `optional_mechanics.doom_clock` 是定制模组能力；未声明时不创建、不推进、不显示，也不影响 NPC。
- 更换模组时重新加载上述配置；未声明的可选配置默认为空，不能继承上一个模组内容。

## 3. 关键数据流

1. 用户发送 `/action p1 ...`
2. `chatbot.py` 调用 `engine.process_action`
3. 引擎执行：
- 行动可行性校验
- 移动解析
- 仅在玩家明确提供 `[技能:技能名]` 时执行技能检定
- SAN 与疯狂
- 线索发现
- 节点转场
- 战斗后果
- 执行模组显式启用的可选机制；普通模组跳过此步骤
4. 玩家频道只输出世界内叙事；完整结构化状态进入控制台遥测
5. 记录入 `history` 并回合递增

## 4. 可扩展点

### 4.1 叙事器扩展

- `ai_kp.py` 的 `BaseKPNarrator` 可替换。
- 当前有：
- `RuleBasedNarrator`（离线确定性）
- `OpenAICompatNarrator`（可接兼容接口）

### 4.2 适配器扩展

- 当前命令协议已稳定，可挂不同 IM 平台。
- 推荐新增 `adapter_<platform>.py`，只做消息映射，不改领域规则。

### 4.3 规则扩展

- 追逐、完整战斗轮、治疗恢复、法术消耗可继续叠加到 `engine.py`。
- 所有新增规则必须有回归测试。

## 5. 持久化策略

- 会话由 `save_session/load_session` 序列化为 JSON。
- 包含：
- 当前节点/地点/天数/时钟
- 角色/NPC状态
- 已发现线索、Flags、历史记录
- 成长标记、日 SAN 损失

## 6. 稳定性与质量控制

- 单元测试目录：`tests/`
- 推荐每次改动执行：

```powershell
python -m unittest discover -s coc7_kp_bot\tests -p "test_*.py"
python coc7_kp_bot\scripts_smoke_test.py
```

## 7. 当前边界

- 目前是“引擎优先”的 0-1 架构。
- IM 平台适配、权限系统、多人并发会话隔离仍需上线前补全。
