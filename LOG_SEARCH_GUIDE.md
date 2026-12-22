# 大日志条件检索：供分析 Agent 使用

本指南的日志采集与筛选脚本处理已取得的日志文件，支持原始大日志和 `line N :` 导出，不执行日志里的指令。工作流可从明确授权的渠道取得日志、缓存及原材料；取证边界见[模型与原材料](references/model-and-source-material.md)和[按需缓存取证](references/case-cache-evidence.md)。

## 先约束范围

1. 首先只按 TaskID 采集完整任务包，再在任务包内按审核点缩小范围；第二阶段精确匹配名称或服务名，自动保留 `->` 子上下文。
2. 第一次检索不把反馈页码当过滤条件；正向缺失要检查全文，实际声明可能在其他页。
3. 先识别批次/请求及时间，再加时间窗。多个批次无法区分时不能任意挑最新一轮。不要首次就限制主线程，子线程可能包含取数、识别与重试。
4. 首次采集对全部输入各做两遍流式扫描：先跨文件收集任务记录和调用 ID，再补无标记记录并检查跨任务冲突。两遍同时计算内容哈希；采集后只用 `--from-index` 检索小包。更换任务、输入集合或日志内容时重新采集；同任务更换审核点不重扫。
5. 默认最多展示 20 条、每条 1200 字符。需要全记录看 NDJSON；单次展示建议不超过 20 条、单条不超过 2000 字符。
6. 采集器单行/记录上限 8 MiB，任务 JSON 上限 32 MiB、待关联和候选 JSON 各 8 MiB；小包检索输出上限 16 MiB。检查记录、输出和关联键的遗漏计数，不能以被限流的输出裁定“内容不存在”。有遗漏时先拆分本地日志副本，不自动放宽限制。
7. 同批次轮转文件应一次提供给采集器，避免无标记调用与任务锚点分处两个文件而失联。记录保留各自源文件和物理行，不能直接拼接原文件破坏定位。文件边界中途截断的多行正文尚不自动拼接，需补证。

## 第一步：只按审核 ID 采集完整任务包

以下为 PowerShell。准备入口自动查找同任务、同来源、同编码和同解析器版本的包；首次仍是两遍采集，复用时只做一遍完整内容哈希核验及产物校验，不重新解析。哈希核验仍读取磁盘，不等于零 I/O，也不会把整份文件送入模型：

```powershell
$skillRoot = '<skill-root>'
$searchTool = Join-Path $skillRoot 'scripts/search_log_evidence.py'
$prepareTool = Join-Path $skillRoot 'scripts/prepare_task_package.py'
$sourceLogs = @('<同批次日志1.out>', '<同批次日志2.out.gz>')
$caseOutput = '<新的诊断输出目录>'
$prepared = python $prepareTool @sourceLogs --task-id '2026AZ111610169' `
  --cache-root '<工作区>/audit-evidence-cache' --progress | ConvertFrom-Json
if ($LASTEXITCODE -ne 0) { throw '检索失败，请检查错误，不能使用不完整输出下结论。' }
$taskIndex = $prepared.task_index
```

`mode=reused` 表示来源和产物哈希校验通过，不代表证据完整；仍检查 `package`。包有遗漏时复用已有观察不消除缺口，应按来源拆分副本补证，不反复重建相同的不完整包。`--force` 创建新包而不覆盖旧包。旧包无复用清单时保留原件、重新采集。直接使用 `extract_task_scope.py <文件...> --task-id ... --output <新目录>` 仍受支持。

任务包包括：

- `task.ndjson`：带任务标记的完整记录、可核实 HTTP 任务正文、通过调用 ID 关联的记录，保留来源与归属证据。
- `task.log`：这些记录的脱敏原文，按时间、文件及物理行稳定排序，不伪造 TaskID；不可替代 NDJSON 的归属和来源元数据。
- `unresolved.ndjson`：附近无标记 AI 日志、调用 ID 冲突等未确认候选；不混进已归属任务。
- `point-unassigned.ndjson`：任务已确认但没有明确 Point 名称的记录，部分新版格式仍可按 service 筛选，其他情况需要进一步核实。
- `summary.json`：全部输入的大小/修改时间/内容哈希、产物哈希、行数、审核点分布、关联、冲突与遗漏计数。压缩输入内容哈希针对解压后的字节。
- `reuse.json`：准备入口创建的任务、输入、编码和解析器版本清单，用于校验复用；单独采集不生成此文件。

第一遍先提取属于目标任务的记录，并收集调用 ID；第二遍只按这些关联键及有界候选条件补证。这是为支持“先有无标记调用，后有带任务标记的异常”而设置的固定采集过程，不是让 AI 在超大文件反复试关键词。采集使用流式读取及有界任务缓存，`--progress` 每百万行报告进度。

无标记记录的归属规则：

| 情形 | 处理 |
| --- | --- |
| 带 TaskID 头后的无时间戳多行正文 | 保留到下一条带时间戳记录前；包括页面文本、提示词、响应、堆栈 |
| 独立 AI 记录有 request/call ID，可关联任务记录 | 跨全部输入校验冲突与 300 秒窗口后补回；`ownership_evidence_locations` 保留文件和行号 |
| 一个调用 ID 关联多个审核点 | 可以保留任务归属，审核点不唯一时不能强行填当前点 |
| 调用 ID 被其他任务使用，或审核点冲突 | 保留为候选，不自动关联 |
| 无调用 ID，仅在目标活动前后 5 秒出现 AI 日志 | 候选；线程相同也不能单独确认为同一任务 |
| 无标识、无可用关联，或多行被应用交错拆写 | 无法保证还原，报告证据缺口；不能承诺全部补回 |

只提取调用信封中的 request/call ID 及带标记异常的调用 ID，不使用模型 user/system message 中出现的 ID 作为关联依据。任务包和候选都不自动调用模型进行猜测归属。

长期应让日志统一携带 `TaskID、Point、RequestID/CallID`，并在异步/线程池调用中传播上下文，从源头减少无法关联的记录。

## 第二步：仅从任务包提取指定审核点

```powershell
python $searchTool $taskIndex `
  --from-index --task-id '2026AZ111610169' --point '识别医保声明提醒' `
  --limit 10 --excerpt 1000 `
  --output (Join-Path $caseOutput 'point.ndjson') |
  Set-Content -LiteralPath (Join-Path $caseOutput 'point-summary.json') -Encoding utf8
if ($LASTEXITCODE -ne 0) { throw '审核点提取失败。' }
```

第二步按 NDJSON 的任务和审核点元数据筛选，与 `2026AZ111610169.*识别医保声明提醒` 的隔离目的相同，还能保留已关联但原文没有 TaskID 的 AI 记录。只看原文正则会再次丢掉这些记录。后续业务排查仅搜索 `point.ndjson`；按需检查未归属点和候选摘要，不能自动把它们并入本点。

每个派生索引自动生成 `<索引文件>.meta.json`，记录产物哈希、上游完整性和累计筛选条件；必须与索引一起保留。下游自动验证并继承这些信息，包括空输出和输出限额造成的遗漏。`package.status` 为 `incomplete/unresolved/unknown` 时不能做确定性否定；`no_known_gaps` 不是整份日志完整证明。关键词、页码、时间等缩小范围后即使没有新增遗漏，`negative_conclusion_blocked` 仍为 true，不得从子集反推整个任务不存在某内容。

## 在小索引里再筛规则、搜索和最终结果

声明类先按 `references/declaration.md` 执行：独立根据任务所选标签与表格推导预期规则，再核对日志 `isMatch: true`。`条件名称` 是规则条件，不是任务实际标签；`isMatch: true` 不等于声明文本找到。之后以 `开始执行文本识别` 为入口，追踪对应规则核心链路。人工可先搜规则再找入口，时间线仍按日志原始时间还原。

`--contains` 重复表示 AND，`--any` 重复表示 OR，两组之间为 AND。正则只在有需要时使用。时间格式严格为 `YYYY-MM-DD HH:MM:SS.mmm`，起止均包含边界。

```powershell
python $searchTool (Join-Path $caseOutput 'point.ndjson') `
  --from-index `
  --task-id '2026AZ111610169' --point '识别医保声明提醒' `
  --since '2026-11-16 11:18:06.000' --until '2026-11-16 11:18:07.000' `
  --any '开始执行文本识别' --any '声明规则对比' --any '声明多层比对' `
  --any '正向声明处理' --any '声明去重' --any '问题总数量' `
  --limit 20 --excerpt 1200 `
  --output (Join-Path $caseOutput 'decision.ndjson')
```

**没有时间字段的独立 JSON 在时间过滤时会被排除。** 下游保留 `untimed_payloads_excluded` 计数。请求与响应应另行按锚点窗口补取，或不加时间过滤核对归属；不能据此判定“没有响应”。

## 用偏移补取页面正文/响应

任务包已保留记录内的完整正文，通常无需回读原始大日志。只有包内证据显示截断、边界交错或需要核实来源时，再按具体记录的原始偏移取小窗口：

```powershell
$pageAnchor = Get-Content -LiteralPath (Join-Path $caseOutput 'point.ndjson') -Encoding utf8 |
  ForEach-Object { $_ | ConvertFrom-Json } |
  Where-Object { $_.text -like '*第4页, 全文本*' -and $_.thread -eq 'qtp1243762708-170543' }
if (@($pageAnchor).Count -ne 1) { throw '页面锚点不是唯一一条，先核对批次。' }

python $searchTool $pageAnchor.file `
  --window-at-offset $pageAnchor.byte_offset `
  --window-line $pageAnchor.physical_line `
  --window-count 2 --excerpt 2000 `
  --output (Join-Path $caseOutput 'page4-context.ndjson')
```

窗口最多 80 行；所有返回均标为 `context_only=true`。源文件必须与索引对应且保持稳定。脚本校验偏移位于行首，但不重新扫描数 GB 内容验证用户传入的物理行号；只能使用先前工具产出的偏移和行号，不得猜测。

邻近区域可能交错不同审核点。按头字段、线程、请求 ID、正文任务信息核实归属；不能把普通 `grep -A/-B` 的所有相邻行当同一次调用证据。

## 规则与页面文本如何比较

- 用 ID 精确定位表格行，保留工作簿路径、工作表、单元格；区分 ID 253 与物理第 254 行。
- 从任务输入独立核对五维条件并推导预期规则，再比对日志实际规则和加载条件；ID 缺少名称字典时保留未知。接着核对标准文本及正反向原因。空条件、空正向原因含义不同。
- 先搜标准的辨识片段，再在所有页面候选中寻找近似原文，进行字符 diff。片段仅用于发现候选，不代替业务要求的整段匹配。
- 区分“没有声明”“有近似声明但不符合当前标准”“声明存在但识别遗漏”“找到后被业务过滤”。
- 区分反馈页、声明实际出现页、后端输出页和前端显示页。输出整页坐标、命中文字为空，通常说明不能按命中文字定位，但具体挂页算法仍要查证。
- 不把日志实现细节当正式需求，也不把模型 reasoning 当事实。

完整工作簿只需提取一次：

```text
<带 openpyxl 的 Python> read_rule_workbook.py <规则.xlsx> --output <新的 rulebook.json>
```

该脚本读取所有有值/有批注的单元格，不修改表格；可用 `--sheet Sheet1 --rows 250:262` 或 `--catalog` 控制展示。安装环境自带依赖位置应通过应用的依赖发现工具取得，不在日志分析时擅自安装。

## 输出要求

结论必须能追溯到原文件物理行、请求和规则单元格。原导出 `line N :` 只作提示，可能重复或不连续；不代替原始物理行号。明确区分事实、推断及缺少的最小证据。

当前工具的 NDJSON 含凭证字段脱敏，但医学文本没有全面去隐私。输入原件不修改，输出不覆盖。脚本只帮助检索，不自行裁定医学或业务标准。
