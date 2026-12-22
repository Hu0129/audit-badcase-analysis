# 小日志通用诊断

用于需要调用、重试、最终响应预诊断的本地小日志；二维码专用排查不先走此路径。输入原日志，不重解析任务包的 `task.log`，否则会丢失调用关联元数据。大日志走 `prepare_task_package.py` 和索引检索。

## 直接分析

已知任务 ID 时直接执行，只有任务未知或需确认清单时才用 `--list`：

```text
python <skill>/scripts/analyze_logs.py <日志路径...> --task-id <任务ID> --audit-point privacy --feedback <反馈描述> --output <新目录>
python <skill>/scripts/analyze_logs.py <日志路径...> --list
```

`--audit-point` 支持 `privacy`、`extreme-language`、`concise-prescription`、精确服务名或日志 Point 名。省略时逐服务分析，不把不同审核点当作彼此补审。不同 Point 共用服务且未指定 Point 时，先使用任务包路径隔离，不将它们合并诊断。

支持 UTF-8 `.txt/.log/.out`、轮转文件及 `.gz`；可用 `--encoding gb18030`。UTF-16 先转换为 UTF-8 副本，不覆盖原件；不自动解压 ZIP 或运行附件。

单行上限 8 MiB，单文件原始及解压后各 128 MiB，总解压数据 512 MiB，不能自动放宽。超过时切换流式任务包采集，必要时拆分本地副本。零解析结果可能是格式不兼容，不能认定任务不存在。

## 反馈与批次

- `--feedback` 保存完整问题描述；`--query` 仅填可检索的原词或片段，不填“第几页没有提示”。未知原文时先省略 query。
- `--page` 只优先展示反馈页候选，不丢弃无页码调用、不猜图片页码；全文缺失类问题不能只查反馈页。
- `--since/--until` 使用日志本地时间，例如 `2026-11-26 15:22:56.196`。多个批次仍混在一起时先补时间范围，不任意选一批。
- 通用分析器兼容旧版同服务同线程的有限时间继承；这只是弱关联。没有请求 ID 支撑的继承记录不能单独用于确定性归因，必要时改用任务包的严格调用 ID 关联。

输出 `analysis.json`、`report.md`、`task-log.txt`，记录调用参数与工具哈希。先读报告和计数，只补必要 JSON 字段，通过原文件物理行复核关键证据。脚本仅做技术预诊断，最终业务结论按技能主文写入 `diagnosis.md`。
