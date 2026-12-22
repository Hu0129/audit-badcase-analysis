# 声明类审核点：基于源码的日志排查流程

## 适用范围与源码版本

本流程覆盖文本识别服务中的六个常规声明点：推广、非推广、公众/患者、医保、AE、内部材料。依据本地独立工作树 `product-audit-case` 的 `origin/master` 快照，提交 **`5fb3840caa8fdcb4e62e39bbefa023b66f045881`**，核对日期 **2026-11-27**。

源码位置：`C:/Users/32531/.codex/worktrees/declaration-log-analysis/product-audit-case`。以下代码链接均指该固定快照；方法、行号、文件校验值见本目录 `declaration-source-manifest.json`。

这份说明记录该提交的实现行为，不替代业务需求；历史日志的部署提交、实际配置和数据库规则未确认时，不能把最新实现当作历史任务的全部事实。`IDENTIFY_UNIFIED_DECLARATION` 及“特定类型研究明示”的 Agent 分支不套用本流程。

## 固定检索边界

```text
原始大日志
  ↓ extract_task_scope.py：按审核 ID 采集，保留多行记录并补关联调用
任务包 task.ndjson
  ↓ search_log_evidence.py --from-index --point：按审核点元数据提取
审核点包 point.ndjson
  ↓ 确认批次 → 输入标签 → 预期规则 → 实际规则 → 核心搜索 → 去重 → 最终响应
可追溯结论
```

后续检索只在审核点包中进行。无审核 ID 的独立调用优先按 request/call ID 关联；只有线程或时间接近时保留为未确认候选。补回记录的归属存在元数据中，不能再次仅用原文正则丢掉它们。原始文件仅在包存在明确证据缺口时，按已知行号/偏移补取小窗口。

具体命令见 Skill 目录的 `LOG_SEARCH_GUIDE.md`。默认先看摘要和少量关键记录，不一次把整个任务包或规则表送入模型。

## 审核点、规则名称和执行函数

| 请求审核点 code | 日志常见 Point 名称 | 规则表/缓存审核点名称 | 函数类 | 组 |
| --- | --- | --- | --- | ---: |
| `IDENTIFY_PROMOTION_AUDIENCE_DECLARATION` | 识别推广材料受众声明提醒 | 推广材料受众声明提醒 | `PromotionAudienceDeclarationAuditFunction` | 1 |
| `IDENTIFY_NON_PROMOTION_AUDIENCE_DECLARATION` | 识别非推广材料受众声明提醒 | 非推广受众声明提醒 | `NonPromotionAudienceDeclarationAuditFunction` | 1 |
| `IDENTIFY_PUBLIC_PATIENT_AUDIENCE_DECLARATION` | 识别公众/患者疾病教育材料受众声明提醒 | 公众/患者疾病教育材料受众声明 | `PublicEducationAudienceDeclarationAuditFunction` | 1 |
| `IDENTIFY_MEDICAL_INSURANCE_DECLARATION` | 识别医保声明提醒 | 医保声明提醒 | `InsuranceDeclarationAuditFunction` | 2 |
| `IDENTIFY_AE_REPORT_DECLARATION` | 识别AE报告声明提醒 | AE报告提醒 | `AeReportDeclarationAuditFunction` | 3 |
| `IDENTIFY_INTERNAL_MATERIAL_AUDIENCE_DECLARATION` | 识别内部材料受众声明提醒 | 内部材料受众声明 | `InternalAudienceDeclarationAuditFunction` | 1 |

Point 头来自请求中的审核点名称，规则加载使用另一套枚举名称；不能假设两者字符串相同。优先用 code 确认身份，再核对实际日志名称。此版本非推广枚举内部 name 还有“受g众”拼写，不能将其机械当作外部日志的唯一名称。

六个类的 `@UseCase(... useLLM=false)` 均走规则文本审核。它们保留的 `execute2` 是旧实现，入口调用的是 `AuditFunction.execute`，普通点继承模板方法，AE 重写正反向方法；不能将旧方法里的查询表或日志标记当作当前必经步骤。

## 源码执行链

```mermaid
flowchart TD
    A[AbstractAuditor 接收请求和打印参数] --> B[TextRecognitionAuditV3.beforeExecute]
    B --> C[判断推文分支、补 OCR、字体映射]
    C --> D[doExecute 校验材料类型和审核点]
    D --> E[按 UseCase 找到审核函数]
    E --> F[AbstractDeclarationAuditFunction.execute]
    F --> G[刷新字典与规则、按点加载规则]
    G --> H{当前规则五维匹配?}
    H -- 否 --> I[下一条规则]
    I --> H
    H -- 是 --> J[正向原因存在则执行正向]
    J --> K[反向原因存在则执行反向]
    K --> I
    I --> L[全部规则结束]
    L --> M[TextRecognitionAuditV3 去重和过滤]
    M --> N[最终响应 output 与 errorMessages]
```

人工可以先核对规则再回找入口，执行时间线仍按真实时间还原。入口会先处理空材料类型：`approvalFileType == null` 时在打印“开始执行文本识别”前直接返回。因此没看到入口日志时，不能单凭此认定函数未被调度或材料已通过。

## 逐步排查清单

### 0. 确认任务、审核点、执行批次和证据完整性

在审核点包中记录 `TaskID、Point/code、Request ID、业务起止时间、原文件 ID、转换 PDF ID`，同时查看采集摘要的遗漏、候选和未归属点计数。原始文件名日期不作为执行时间。

`Content Parameters (BASE/ENUM)` 和 HTTP 正文可能是多行，必须读取整条记录。模型调用 ID 与审核请求 ID 不必相同，重试也可能生成新调用。相同任务的多个请求不可混为一轮。

输出：本次唯一范围和证据缺口。若版本未知，保留未知；可继续解释已观察到的局部链路。

### 1. 提取实际提交标签，独立推导应匹配规则

从任务输入取得五维：`material_properties、medical_education_sub_categories、file_type_level_3、target_audience、apply_channels`。使用同环境、同版本字典与规则表独立计算候选规则，记录表格单元格和排除原因。

代码将条件按换行拆分；分发渠道中的 `-` 被移除；文件类型和渠道取路径末级名称，兼容 `>` 与 `＞`，字典 key 去空白。文件类型是三级业务标签，不是文件扩展名。推广/非推广还会展开“【三方渠道】下的所有选项”。

本提交的五维判断为 AND，每个维度有以下区别：

| 规则解析结果 | 代码含义 |
| --- | --- |
| `null` | 规则原始条件为空，不限制 |
| `[]` | 原始条件非空但没有解析到有效 ID，不匹配 |
| 非空 ID 集合 | 与任务该维度 ID 有交集则匹配 |

任务字段为空不能自动解释为规则不限。部分名称解析失败但仍有有效 ID 时，代码保留有效子集；不是一律整维失败。第三方渠道的专用解析若最终没有 ID，还可能返回 `null`，需要单独检查该分支，不能将默认解析口径直接套上。

缺少可信字典时，区分“核对日志中已解析 ID 的交集运算”与“独立核实名称到 ID 的映射”；后者不能靠 `isMatch:true` 或规则条件日志自行证明。

代码：[compareRule](C:/Users/32531/.codex/worktrees/declaration-log-analysis/product-audit-case/product-audit-case-text-recognition/src/main/java/com/nullht/product/audit/function/AbstractDeclarationAuditFunction.java:203)、[matchField](C:/Users/32531/.codex/worktrees/declaration-log-analysis/product-audit-case/product-audit-case-core/src/main/java/com/nullht/product/audit/core/model/dto/DeclarationCondition.java:33)、[字典解析](C:/Users/32531/.codex/worktrees/declaration-log-analysis/product-audit-case/product-audit-case-core/src/main/java/com/nullht/product/audit/core/tools/DeclarationAuditCache.java:193)。

### 2. 核对入口、实际规则配置与匹配结果

按以下日志标记查找，读取匹配行后面的五维明细，不只看一行 true：

```text
开始执行文本识别，审批文件类型: ... 审核点: ...
执行审计函数: ...
规则数量: ...
【声明规则对比】规则ID ..., 条件名称 -> ...
【声明规则对比】规则ID ... isMatch: true/false
材料属性:      规则ID集合 == 任务ID集合 true/false
医学教育子分类: ...
文件类型:      ...
目标受众:      ...
分发渠道:      ...
```

收集全部实际匹配规则，与第一步预期集合对比。`isMatch:true` 仅证明标签条件通过，不证明声明存在。预期与实际不同，应先定位字典、配置或条件判断，不直接归因 OCR。

规则从数据库加载，`priority_flag` 降序；同优先级没有额外 ID 排序。`编号` 是循环下标，规则 ID 与工作表行号也不同。汇总“处理规则数”是该点加载的规则总数，不是 true 的规则数量。

当前版本每次模板执行先调用 `DeclarationAuditCache.refresh()`，刷新字典、规则和全局提醒数据；不是仅启动时加载。若规则表与日志不一致，先核对当时数据库内容、环境、分支和部署提交，不直接写“启动缓存未刷新”。刷新日志也可能出现在任务包共享记录中。

代码：[入口与调度](C:/Users/32531/.codex/worktrees/declaration-log-analysis/product-audit-case/product-audit-case-text-recognition/src/main/java/com/nullht/product/audit/TextRecognitionAuditV3.java:142)、[模板循环](C:/Users/32531/.codex/worktrees/declaration-log-analysis/product-audit-case/product-audit-case-text-recognition/src/main/java/com/nullht/product/audit/function/AbstractDeclarationAuditFunction.java:155)、[数据库刷新](C:/Users/32531/.codex/worktrees/declaration-log-analysis/product-audit-case/product-audit-case-core/src/main/java/com/nullht/product/audit/core/tools/DeclarationAuditCache.java:56)。

### 3. 先确定正向还是反向，再确定实际待搜索文本

正向开关是 `reasonForward` 非空，而不是 `declarationText` 非空。日志“正向文本为空，无需处理”实际检查的是正向原因。正向原因的第一行非空文本用作 tips，第二行非空文本用作 reason。

普通正向声明按换行拆成多个备选文本，**任意一个找到即满足该规则**。所有备选都未找到才生成正向问题；已找到的文本加入 `existTexts`，供反向结果去重。若配置正向原因却没有有效声明文本，循环无候选、match 仍为 false，会产生缺失问题，应检查配置。

反向仅在 `reasonReverse` 非空时执行：

- 正向原因为空：自反检查，检出该规则的禁止声明则报错；此分支直接传 `PRECISION`，不能因文本里有 `...` 就认定使用了正则。
- 正向原因非空：同组候选检查。组 1 先整点剔除当前点及配置了相同正向文本的点，再剔除相同单条文本；医保/AE 所属组不能照搬该整点排除逻辑。AE 本身重写反向流程，见后文。

跨点候选来源于该组全部规则的声明文本，不会再逐条用当前任务的五维筛选对方规则。应查“场景2审核点剔除明细”“反向候选审核点”“候选声明数”，再查真正搜索的文本。

普通正向和跨点反向中，包含 `...` 的模板展开为 `.{0,50}` 后使用正则；其他文本用 `PRECISION`。

代码：[正向处理](C:/Users/32531/.codex/worktrees/declaration-log-analysis/product-audit-case/product-audit-case-text-recognition/src/main/java/com/nullht/product/audit/function/AbstractDeclarationAuditFunction.java:336)、[反向候选](C:/Users/32531/.codex/worktrees/declaration-log-analysis/product-audit-case/product-audit-case-text-recognition/src/main/java/com/nullht/product/audit/function/AbstractDeclarationAuditFunction.java:417)、[反向处理](C:/Users/32531/.codex/worktrees/declaration-log-analysis/product-audit-case/product-audit-case-text-recognition/src/main/java/com/nullht/product/audit/function/AbstractDeclarationAuditFunction.java:490)。

### 4. 核对实际文本层、搜索范围和字符差异

默认执行顺序为 **OCR 逐行文字 → 结构化文本 → PDF 文件解析文本 → 跨页合并句子**。以 `DeclarationTextSourceProperties.effectiveLayers()` 的方法体及本次日志为准：类注释/枚举注释仍写“结构化优先”，与实际默认方法顺序不同。

四个配置项位于 `declaration.text-source`：`ocr-line、structured-text-first、pdf-text-fallback、cross-page-sentence-fallback`。关闭全部配置时方法防御性回退到 OCR 层；不能认为“全部关闭等于不审核”。

| 层 | 数据来源 | 排查重点 |
| --- | --- | --- |
| 逐行识别文字 | `paddleOcrLinePraseResults` | OCR 错字、缺字、行拼接；入口会将 `內` 替换为 `内` |
| 结构化文本 | `paddleBlockParseResults` | 块文本是否完整，块级位置与行级位置不同 |
| PDF 文件解析文本 | `poiLinePraseResults`，空时惰性转换 | 图片等材料该层可能无文字，不自动视为故障 |
| 跨页合并句子 | `TweetAnalysis` 派生的跨页合并单元 | 无推文结构时可能为空；核对该层实际输出的页和位置 |

一层命中即短路，后续没有搜索记录属于正常路径。日志 `n/m` 的 m 是生效总层数，不证明每层都运行过。待匹配文本/命中文字的部分日志只展示前 60 字，“...”可能只是显示截断；它不改变匹配时的完整文本。

PPT 版面按页从前向后搜索，命中即返回；其他版面整层全文找一个，`searchCount=1`。版面判断经过 `PptHelper` 的文件类型、PDF 元数据/页面尺寸规则，不能只看扩展名。层的优先级高于跨层的页码先后，不是把四层所有结果汇总后取最早页。

`PRECISION` 的真实含义：先归一化再用 `indexOf` 查子串。普通声明默认去空白/标点、全半角映射、转小写、映射部分拉丁变音字符；没有医学同义词替换。“适应证/适应症”仍是不同字符串。正则默认保留表达式语法，搜索文本按指定选项归一化；不能把正则本身按普通声明去标点后再猜行为。

对“声明明明存在却报缺失”，先在当前点包的所有页找辨识片段，再完整比较候选声明和标准；依次检查错字、缺字、模板、实际归一化选项和拼接边界。反馈页码不作为全文缺失检查的硬过滤。

代码：[层顺序与配置](C:/Users/32531/.codex/worktrees/declaration-log-analysis/product-audit-case/product-audit-case-core/src/main/java/com/nullht/product/audit/core/config/properties/DeclarationTextSourceProperties.java:56)、[逐层搜索](C:/Users/32531/.codex/worktrees/declaration-log-analysis/product-audit-case/product-audit-case-text-recognition/src/main/java/com/nullht/product/audit/function/AbstractDeclarationAuditFunction.java:700)、[层内搜索](C:/Users/32531/.codex/worktrees/declaration-log-analysis/product-audit-case/product-audit-case-text-recognition/src/main/java/com/nullht/product/audit/function/AbstractDeclarationAuditFunction.java:827)、[精确子串匹配](C:/Users/32531/.codex/worktrees/declaration-log-analysis/product-audit-case/product-audit-case-core/src/main/java/com/nullht/product/audit/core/utils/TextLocator.java:349)。

### 5. 分开记录空数据、未命中、部分故障和全层故障

| 观察 | 本版本行为 | 能得出的结论 |
| --- | --- | --- |
| 某层可用行数 0 | 空结果，继续下一层，不算异常 | 该层无文本；不能写成“成功校验没有声明” |
| 有数据但未命中 | 继续下一层 | 该层未匹配当前标准 |
| 某层异常，后层命中 | 采用后层结果，保留异常告警 | 有命中，同时存在层级故障 |
| 部分层异常，其余未命中 | 告警，仍可按缺失/未检出生成结果 | 内容结论受缺损文本层影响，需要复核 |
| 生效层全部异常且无命中 | 抛出异常使审核走失败路径 | 检查最终 errorMessages/失败状态；不能自行推定 HTTP 状态 |

若四层均为空，也不满足“全部异常”；实现仍可能生成缺失提醒。发现此路径应先补材料提取证据，不能独立裁定原稿缺少声明。

代码：[层级异常处理](C:/Users/32531/.codex/worktrees/declaration-log-analysis/product-audit-case/product-audit-case-core/src/main/java/com/nullht/product/audit/core/utils/TextSourceLayerLocator.java:135)。

### 6. 解释为什么报这一页、为什么是整页高亮

普通声明正向未找到时：

```java
pageNumber = ctx.isTwitterChannel() ? max(ctx.getPageNumberSet()) : 1;
```

`pagePositon(ctx, pageNumber)` 生成 `[0,0,width,height]` 的整页位置。这是缺失问题的展示位置，不能反推该页必须包含声明，也不能反推系统只搜索该页。

`isTwitterChannel` 由业务条件计算，包含“其他视频等类型＋微信/三方渠道”，以及特定材料属性/患者教育类型/受众的另一条件；不能凭文件名“推文”或某个渠道单独断言。核对“满足推文条件1/2”“文件类型或分发渠道满足推文类型”等实际日志。

反向问题的位置来源于命中层的行/块，`addProblem` 后还可能进行坐标优化；需要核对 `position.matchText、bbox、page_number`，而非只看规则原文。`extension.forwardPoint/reversePoint` 是 `Problem` 生成时附加、再复制到最终 finding 的归属标签。

代码：[选页条件](C:/Users/32531/.codex/worktrees/declaration-log-analysis/product-audit-case/product-audit-case-text-recognition/src/main/java/com/nullht/product/audit/function/AbstractDeclarationAuditFunction.java:337)、[整页坐标](C:/Users/32531/.codex/worktrees/declaration-log-analysis/product-audit-case/product-audit-case-core/src/main/java/com/nullht/product/audit/core/model/dto/Problem.java:142)、[推文判断](C:/Users/32531/.codex/worktrees/declaration-log-analysis/product-audit-case/product-audit-case-core/src/main/java/com/nullht/product/audit/core/helper/AuditHelper.java:83)。

### 7. 跟到最终去重，不能在“找到/发现问题”处结束

当前 `deduplicateFindings` 的实际顺序：

1. 遍历输出，遇到第一个带 `forwardPoint` 的 `PageDetail` 就加入结果并 `break`；最终只保留这一条正向问题，反向候选和其余正向均不会一并保留。
2. 没有正向问题时，对反向按 `reversePoint` 分组。
3. 优先用材料实际命中文字判断是否已被 `existTexts` 中的正向声明覆盖；命中文字为空才退回规则原文比较。覆盖则移除。
4. 内部材料反向模板 `仅供...内部 / 仅供...年会 / 仅供...公司` 在该提交会专门被移除；有对应“按误报移除”日志。
5. 每个剩余反向组取页码最小的一条，**随后又从这些组结果只取第一条**。分组容器是 HashMap，不能声称跨组一定保留全局最早页或最高优先级点。
6. 对剩余结果按页码、tips、reason、text、位置框再去重，写回 `ctx.output`。

因此，前面发现多条而最终只有一条可能是当前代码的压缩行为；业务是否认可该压缩，仍需需求口径确认。不能把某条中间候选直接当最终返回。

代码：[去重完整方法](C:/Users/32531/.codex/worktrees/declaration-log-analysis/product-audit-case/product-audit-case-text-recognition/src/main/java/com/nullht/product/audit/TextRecognitionAuditV3.java:221)、[正向覆盖反向](C:/Users/32531/.codex/worktrees/declaration-log-analysis/product-audit-case/product-audit-case-text-recognition/src/main/java/com/nullht/product/audit/function/AbstractDeclarationAuditFunction.java:122)。

### 8. 对齐最终响应并完成归因

匹配相同任务、请求和审核点的最终响应，检查 `output、errorMessages、success/code`，保存页码、tips、reason、text、matchText、bbox、extension。请求体中的 `output=[]` 不是最终返回；HTTP 200 也不是所有审核单元成功的充分证据。

将结论归到可核实的一层：输入标签 / 字典解析 / 规则配置 / 标准文本差异 / 提取缺失 / 搜索策略与拼接 / 反向候选过滤 / 结果去重 / 坐标输出 / 调用异常 / 证据不足。先说明已确认事实，再列推断及最小补证项，不从一次分析自动修改业务标准。

## AE 点必须单独走的分支

AE 保留五维规则匹配，但重写正向、反向方法。正向优先检查沃瑞沙，其次优赫得，其他为 AZ 通用；同时含两品牌时以代码分支顺序为准。

- AZ 通用：正则要求“不良事件 → 4008208116 → 8008208116”的顺序，默认去标点归一化；不是三个关键词任意顺序出现就必然通过。
- 优赫得、沃瑞沙：使用专用正则，保留标点结构并统一空白/全半角/大小写，邮箱的 `@` 与点、号码边界等受约束；沃瑞沙兼容“形式/方式”。
- 正向会按邮箱/号码预筛文本单元，先单行/单块搜索；未命中再整层拼接。核对“逐单元搜索命中/未命中”“改用整层拼接搜索”，不能只看全文是否包含邮箱。
- AE 缺失页：先取全文最大页；若有简明处方页则取其中最小页；推文分支最后覆盖为全文最大页。不能套普通声明的非推文第 1 页。
- AE 禁用规则（正向原因为空）反向检查三类报告声明；正向原因非空时按品牌选择其他声明。以方法返回列表为准：当前沃瑞沙分支反查优赫得；优赫得分支返回沃瑞沙及 AZ；默认分支返回优赫得及沃瑞沙。优赫得分支注释写“AZ 可共存”但实际返回列表包含 AZ，存在注释与执行逻辑冲突，排查应记录冲突而非照注释裁决业务。

代码：[AE 正向与选页](C:/Users/32531/.codex/worktrees/declaration-log-analysis/product-audit-case/product-audit-case-text-recognition/src/main/java/com/nullht/product/audit/function/AeReportDeclarationAuditFunction.java:54)、[AE 反向](C:/Users/32531/.codex/worktrees/declaration-log-analysis/product-audit-case/product-audit-case-text-recognition/src/main/java/com/nullht/product/audit/function/AeReportDeclarationAuditFunction.java:115)、[实际反查列表](C:/Users/32531/.codex/worktrees/declaration-log-analysis/product-audit-case/product-audit-case-text-recognition/src/main/java/com/nullht/product/audit/function/AeReportDeclarationAuditFunction.java:194)。

## 缓存与旧说明的修正

这份提交的注释提到 `processedForwardKeys / reverseTextSearchCache`，但本模块和 core 的实际代码没有这两个缓存字段/读写，正反向方法直接调用 `matchText`。不要用“搜索结果缓存命中所以未打印搜索”解释缺失日志。规则/字典刷新、材料预处理缓存、PDF 首次转换以及 `existTexts` 集合是不同机制。

同理，不能从注释推定结构化层优先、所有正向均保留、反向每点一条均返回、或 AE 品牌声明共存。排查依据应为方法体、实际配置及本轮日志；业务是否应这样做由需求版本另行确认。

## 当前医保案例如何套用

`2026AZ111610169 / 识别医保声明提醒` 的完整点包中，规则 253 的五维记录为：材料 `[3269]` 对 `[3269]`；子分类 `null` 对 `[null]`；文件类型 `[205]` 对 `[205]`；受众规则含 `3282—3294`，任务为 `[3282,3287]`；渠道规则 `null` 对任务渠道集合。按该提交的交集算法，这组已解析 ID 会通过；名称到 ID 的独立字典核对仍需对应环境数据。

第 4 页提取文本为“获批适应证”，标准为“获批适应症”；普通默认归一化不会合并这两个字。日志三个有数据的层均未命中，第四层为空；最终生成正向问题。该任务已记录推文分支、总页数 5，因而与源码“推文取最大页＋整页坐标”的路径一致。原稿是否识别错误及两种表述是否应等价仍需原稿/业务口径；不能把本次结论写成系统已核实原文件没有声明。

## 输出模板

```text
范围：任务 / 审核点 code 与名称 / 请求 / 时间 / 源码与规则版本
规则：任务五维标签 → 预期规则集合 → 实际规则集合 → 差异
核心链路：正向/反向 → 标准与策略 → 各层数据/命中/异常 → 候选过滤
最终结果：去重前后 → 返回页/坐标/文案 → 最终响应与错误
原因：已确认事实；推断；缺少的最小证据
建议：对应输入、配置、实现或业务规则的处理位置
证据：原日志物理行/记录范围、规则单元格、固定源码提交与方法位置
```

该历史说明来自当时的静态阅读与日志核对；当时未连接数据库、OSS、审核服务器或模型接口，未启动服务，也未验证历史任务的部署二进制与本快照完全一致。这是案例来源说明，不限制后续取证方式。

交付校验：23 个关联源码文件的校验值、22 处源码链接已核对；现有医保审核点包的 175 条完整记录覆盖上述 8 类关键阶段，规则 253 的五维已解析 ID 交集与日志结果一致；当时两套诊断脚本共 25 项测试通过。这些检查不等同于 Java 服务运行测试。该案例校验记录位于工作区 `audit-log-analysis-results/medical-insurance-2026AZ111610169/source-flow-verification.json`。
