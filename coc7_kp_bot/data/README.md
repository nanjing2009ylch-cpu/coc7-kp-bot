# 本地数据目录

此目录只保留运行时本地数据，不应提交规则书原文、规则知识库、会话、角色绑定、日志或测试导出。

如需规则检索，请使用自己有权使用的规则书，通过 WebUI 上传，或执行：

```powershell
python scripts_ingest_rulebook.py --input <你的规则书.pdf> --output data/coc7_rulebook_kb.json
```
