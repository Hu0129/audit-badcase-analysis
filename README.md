# 审核日志问题分析 Skill

按审核点还原医学审核日志，定位误报、漏报、模型异常、规则过滤、去重和高亮定位问题。

## 快速开始

```powershell
python scripts/select_audit_point.py --point "极端用语提醒"
python scripts/prepare_task_package.py <日志文件> --task-id <TaskID> --cache-root <证据目录>
python scripts/search_log_evidence.py <task.ndjson> --from-index --task-id <TaskID> --point "极端用语提醒"
```

先读取对应 `audit_points/<point-id>/SKILL.md`，再执行共享日志流程。

## 审核点路由

`audit_points/registry.json` 将审核点名称映射到独立分析 Skill 和 Git 分支约定：

```text
audit-point/<point-id>
```

已有审核点优先复用既有逻辑。未知审核点先使用通用流程，完成分析后运行 `learn_audit_point.py` 生成草稿；草稿必须人工确认，不能自动变成业务规则。

## 安全边界

- 默认离线，只分析用户提供的本地资料；
- 不重跑审核、不调用模型、不下载原材料；
- 缓存网络请求必须显式授权、显式 `--allow-network` 和指定任务/缓存类型；
- 原始日志、缓存、报告、Token 和个人/医学材料不应提交到公开 Git；
- `no_known_gaps` 不是源日志完整性或业务正确性的证明；
- 源码快照不能冒充线上部署版本。

## 测试

```powershell
python -m unittest discover -s tests -p "test_*.py"
```
