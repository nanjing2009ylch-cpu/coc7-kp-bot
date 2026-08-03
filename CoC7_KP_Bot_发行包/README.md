# CoC7 AI KP 跑团机器人

这是可独立运行的 Windows 发行包。它包含 CoC7 规则引擎、Web 控制台、调试配置页、示例模组、角色卡和可选的 MaiBot QQ 桥接插件。

## 目录

- `INSTALL.cmd`: 首次安装 Python 虚拟环境和依赖。
- `START_WEBUI.cmd`: 启动开团控制台和调试配置页。
- `START_CLI.cmd`: 启动命令行版本。
- `SELF_CHECK.cmd`: 执行全部自动化测试和烟雾测试。
- `config\ai_kp.env`: 填写 AI KP 的兼容接口配置。
- `qq_bridge\Install_QQ_Bridge.ps1`: 将 QQ 桥接插件安装到已有 MaiBot。
- `coc7_kp_bot`: 机器人源码、示例和前端。

## 本地开团

1. 安装 Python 3.11 或更高版本，并在安装程序中勾选 `Add Python to PATH`。
2. 双击 `一键启动跑团机器人.cmd`；首次运行会直接使用本机 Python，浏览器自动打开控制台。
3. 网页按 1-4 步保存 AI 配置、加载模组、创建或导入角色、发送自然语言行动。
4. 技能检定使用下拉框选择，不需要输入任何命令或特殊格式。

完整图形界面流程见 `零命令使用指南.md`。`INSTALL.cmd` 和 `START_WEBUI.cmd` 仍作为兼容入口保留。

首次打开时，可使用 `coc7_kp_bot\samples` 中的 `haunted_manor_module.json` 与 `investigator_linzhou.json` 验证完整流程。

调试与配置页：`http://127.0.0.1:8765/debug.html`

## AI KP 配置

编辑 `config\ai_kp.env`，填写：

```text
COC7_KP_AI_ENDPOINT=https://your-api.example/v1/chat/completions
COC7_KP_AI_MODEL=your-model-name
OPENAI_API_KEY=your-key
```

保存后重新运行 `START_WEBUI.cmd`。也可以在调试配置页临时配置；网页填写的 API Key 仅保留在当前进程内，重启后需重新填写。未配置 AI 时，机器人会使用本地规则叙事，骰点、状态、剧情转场和世界观约束始终由本地引擎执行。

规则书原文及其提取知识库不随公开源码分发。请在拥有合法副本的前提下，通过 WebUI 上传规则书或运行 `scripts_ingest_rulebook.py` 生成本地知识库。

## QQ 群接入

前提：已安装、能正常登录 QQ 的 MaiBot 和 NapCat。

在 PowerShell 中执行：

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\qq_bridge\Install_QQ_Bridge.ps1 -MaiBotRoot "D:\YourPath\MaiBot"
```

脚本会复制桥接插件，并自动把本发行包路径、默认模组和默认规则库写进 MaiBot 插件配置。然后重启 MaiBot。

建议编辑安装后的 `plugins\coc7_kp_bridge\config.toml`：

```toml
admin_user_ids = ["你的QQ用户ID"]
bootstrap_first_user_as_admin = false
```

群内命令：

```text
/coc help
/coc create 角色名
/coc act 调查铁门 [技能:侦查]
>我仔细看看铁门上的血迹
```

## 常见操作

- 模组质检：`/module quality <模组路径>`
- 风险诊断：`/risk <角色ID>`
- 导出战报：`/report markdown <输出路径>`
- 开关引导：`/hint on`、`/hint off`
- 开关保底推进：`/failforward on`、`/failforward off`

更多操作说明见 `coc7_kp_bot\docs\GETTING_STARTED_ZH.md`。

## 注意

- `config\ai_kp.env` 包含密钥时不要发送给其他人，也不要提交到公开仓库。
- `data\uploads`、会话存档和 QQ 角色绑定均在运行后自动创建，不包含在发行包中。
- 运行任何功能异常时，先双击 `SELF_CHECK.cmd`，再查看调试配置页的“运行诊断”。

## QQ/NapCat 启动异常

如果 QQ 弹出 Electron `write EEOF`，这是 QQ/NapCat 的通信管道在进程退出或重启时被提前关闭，通常不是跑团引擎错误。请按以下顺序处理：

1. 关闭 QQ、MaiBot 和 WebUI。
2. 在 NapCat 目录运行 `napcat.kill.qq.bat`，清理残留的 QQ 进程。
3. 重新运行 NapCat 的 `napcat.bat`，确认 QQ 登录完成后再启动 MaiBot 和本发行包。
4. 如果仍然出现，更新或重新安装与当前 QQ 版本匹配的 NapCat，不要直接修改 `application.asar` 或第三方二进制文件。

该错误无法由本项目 Python 引擎捕获，因为异常发生在外部 Electron 主进程；本发行包本身不依赖 Electron。
