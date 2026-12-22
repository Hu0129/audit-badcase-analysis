# 审核点路由与学习

每个审核点都有独立的 `SKILL.md`，由 `registry.json` 注册。运行前先按审核点名称或服务名解析路由：

```powershell
python scripts/select_audit_point.py --point "极端用语提醒"
```

面向用户的统一入口为 `scripts/audit_entry.py`：

- `single`：接收单个 TaskID、审核点、反馈页、预期/实际、日志路径；
- `batch prepare`：按日期读取误报注解，生成审核点分组和人工补日志模板；
- `batch analyze`：人工填好本地日志后，为组内每个任务生成审核点证据包和路由清单。

入口只做确定性采集和分派；业务结论仍由主 Skill 按专属 `SKILL.md` 生成。

已有审核点应优先读取对应 Skill，再执行共享的日志任务包、检索、缓存和报告工具。

## 新审核点

首次遇到未注册审核点时，不直接复制其他审核点规则。先完成通用日志分析，再运行：

```powershell
python scripts/learn_audit_point.py `
  --point "新审核点名称" `
  --evidence-dir "D:\path\to\diagnosis" `
  --output-dir "learned"
```

该命令只生成待人工确认的草稿，不更新正式注册表。人工确认业务规则、适用范围、豁免、证据和回归案例后，再把草稿合并为正式审核点 Skill，并创建对应 Git 分支：

```text
audit-point/<point-id>
```

学习结果只能沉淀“已证实的日志执行逻辑”和“人工确认的业务规则”，不能把单次模型 reasoning 自动变成通用规则。
