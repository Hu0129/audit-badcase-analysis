# 按需缓存取证

用于解释已有任务的误报、漏报或取数差异，不替代任务日志，也不重新执行审核。先锁定 TaskID、审核点、请求/批次、目标页与异常句。仅当缺少当前消费层或对照层的原始文本、且补证会改变归因时，才取缓存。先按现有日志独立判断 badcase；缓存是否可取得不改变日志已支持的判断，只影响尚缺缓存证据的具体原因核实。

## 只拿需要的缓存

不得搜索本机其他目录、历史分析目录或旧任务包来寻找缓存。用户在本次任务中直接提供的缓存文件可以使用；否则只有在缓存确有必要、且本次用户明确授权查询该 TaskID 后，才按下述流程调用接口。仅请求能回答当前问题的缓存类型，不默认全量下载。

| 目的 | 优先缓存 |
| --- | --- |
| 核对材料身份 | `CASE_PDF_ID` 对照日志中的转换 PDF ID |
| 对照 OCR、结构化块和原始 PPT 结构 | `CASE_PADDLE_PPT_STRUCT` 的 `paddleStructResultBoMap`、`contentBlockMap` 和 `pptStructMap` |
| PPT 审核点消费的页结构 | `CASE_PPT_TREE` → `page_by_page_analysis` → 对应页 `ppt_struct`；`page_text` 另记，不代替结构块 |
| PDF 文字层是否仍有相同文本 | `CASE_MUPDF_LINE` → `lineTextInfoList`，按 `page` 保留文本与行号 |
| 推文/长图实际审的段落和句子 | `CASE_TWEET` → 段落、句子、页码和位置；跨页合并单元按当次源码派生，不能用整个段落冒充 |

## Token 前置配置与授权

Token 配置和任务级接口授权是两个独立前提：必须同时满足。Token 应由用户通过公司认可的登录/权限申请流程取得，并具有只读缓存查询权限；不能把聊天中粘贴的应用 Bearer、浏览器 Cookie、日志 URL 或旧任务凭证当作授权，也不能要求用户把 Token 发到聊天里。用户未明确授权本次查询的具体 TaskID 和必要缓存类型时，不发请求。

在 Windows 上，可双击 `scripts/open-cache-token.vbs` 打开本技能的 Token 配置弹框；或直接运行同目录的 `configure-cache-token.ps1`。在弹框粘贴 Token 本体，不带 `Bearer ` 前缀，保存后完全退出并重新打开 Codex，使新进程读取用户环境变量 `AZ_CACHE_BEARER_TOKEN`。弹框仅保存到当前 Windows 用户环境变量，不是加密保险库，也不会调用接口。不要显示、回显、记录或检查 Token 的实际值；重启后只确认变量是否存在，例如用 `[bool]$env:AZ_CACHE_BEARER_TOKEN`，结果应只显示 `True`/`False`。若未配置或无查询权限，停止缓存接口步骤并请用户通过获准流程补充权限或由人工从正常界面导出。

当用户**本次明确表示**已将有只读缓存权限的 Token 本体复制到剪贴板、并授权指定 TaskID 和缓存类型时，Windows 可改用 `scripts/download-case-cache-from-clipboard.ps1`。该入口只在本次进程覆盖可能过期的环境变量，调用同一个固定只读下载器，结束后恢复原进程变量；不将 Token 写入文件、命令参数或用户环境变量，不回显其内容。剪贴板尚未获用户确认、只有“环境变量缺失”、或只有历史授权时不得自动读取剪贴板。每次调用仍须明确任务、环境、缓存类型、全新输出路径和 `-AllowNetwork`；401/403 等错误后同样立即停止，不换凭证重试。

```powershell
& "<skill>/scripts/download-case-cache-from-clipboard.ps1" `
  -TaskId "<本次授权的 TaskID>" `
  -Environment uat `
  -Type CASE_PDF_ID,CASE_PADDLE_PPT_STRUCT `
  -Output "<已有案例目录>/case-cache-selected.json" -AllowNetwork
```

授权流程只有在明确要求 `acw_tc` 且用户可通过批准的安全方式提供时，才配置 `AZ_CACHE_ACW_TC`（仅 Cookie 值，不带键名）。当前弹框只配置 Bearer Token；若必须配置 Cookie 而没有获准的安全配置方式，应停止并请人工处理，不要在聊天或命令行中索取/粘贴。

缓存缺失、无凭证、无权限，或接口返回 401/403、登录跳转、未知响应结构、连接错误时，立即停止本次缓存取证，不重试、不搜索本地缓存、不跳过鉴权、不改用其他接口。请人工补充授权缓存或提供所需缓存文件。继续完成日志能够支持的判断，并将尚未能确认的缓存层原因标为待补证；不要仅因缓存不可用而把日志已支持的 badcase 改判为非 badcase 或整体证据不足。

## 固定只读请求

固定请求：`POST /web/api/case_cache/query_by_task_id_and_type`，只提交 `{"taskId":"<TaskID>","cacheType":"<缓存类型>"}`。环境必须显式选择 `prod`（`ai-pre-review.astrazeneca.cn`）或 `uat`（`ai-pre-review-uat.astrazeneca.cn`），均为固定 HTTPS 主机，不接收任意 URL、不跟随跳转。脚本只接受明确的缓存类型，按类型逐个请求，只在全部响应通过校验后创建新文件。

仅在上述前提均满足后，凭证由本机环境变量注入进程；显式剪贴板入口仅临时覆盖该进程变量。不要在聊天、命令参数、Skill、日志或导出文件记录凭证；不重放粘贴的 cURL。不要输出远端错误正文；缓存内容按内部敏感资料处理。

```powershell
python "<skill>/scripts/download_case_cache.py" --task-id "<TaskID>" --environment uat `
  --type CASE_PDF_ID --type CASE_PPT_TREE --type CASE_MUPDF_LINE `
  --output "<已有案例目录>/case-cache-selected.json" --allow-network
```

这里是 PPT 样例，不是默认必取三种。`--type` 按缺口增减，默认不查所有缓存。需要对新导出独立执行 `--expected-pdf-id` 校验时，随缺失层一起取 `CASE_PDF_ID`。返回按类型放入 `caches`，包含任务 ID、查询时间和服务端记录。实时接口响应形状应在首个获准请求核对；下载失败不是缓存为空。

## 原材料与页面截图

原材料和截图是可用的取证来源，是否获取取决于本案争议和授权范围；不必等日志与缓存全部分析完才使用。获取方式、版本校验和模型辅助要求见 [模型与原材料](model-and-source-material.md)。

- 要确认“页面上到底有没有这句、脚注是否贴着某个极端词、实际批注框落在哪”，可取得**同一次送审版本**的整页截图或原材料并渲染目标页；必要时再看局部放大。截图适合视觉确认，不能替代行序、文本框边界和 OCR 来源。
- 若核心疑问是“文本在 OCR、结构块、PPT 树或 PDF 行中分别是否存在”，用相应缓存比较，不要求用户截图替代结构证据。
- 对 OCR 提取、裁剪坐标、二维码解码或原始版式争议，可直接使用同版 PPT/PDF 复核。说明具体页和字段缺口；具备审核详情 ID、任务与环境及下载权限时，可按 [模型与原材料](model-and-source-material.md)使用 `scripts/download_source_material.py` 获取；否则由用户通过正常授权界面提供。不得猜 OSS/PDF URL，也不把缓存查询权限视为原文件下载权限。

## 用脚本比较同页实际文本

```powershell
python "<skill>/scripts/compare_case_cache_text.py" "<cache-export.json>" `
  --task-id "<TaskID>" --page 23 --expected-pdf-id "<日志中的PDF ID>" `
  --query "#截至2026年11月19日" --limit 1
```

从出错句或原页选短锚点；字形、大小写和空白可能不同，必要时用 `--mode normalized` 或拆成几段 `--query`。脚本只在目标页的各原始单元搜索，输出来源、字段路径、计数和短摘录。`normalized` 只做全半角/大小写/空白归一，**不模拟业务正则**。跨行、跨块或跨页内容须结合原始边界和当次策略复核。`not_exported`、`no_cache_record`、`no_page_data`、`multiple_records`、`unrecognized_schema` 等不是“查过没命中”；同理 `--expected-pdf-id` 核对的是 PDF ID，不证明每层缓存未被覆盖。

| 证据组合 | 可下的结论 |
| --- | --- |
| 同版本、同页原文在另一层存在，在实际消费结构中缺失 | 说明哪一层保留、哪一层缺失，并核对本次分支是否消费保留层或启用回退。若未消费，可定位为输入或回退范围问题，不写成“所有 OCR 都没识别”。 |
| 同版本原页明确有该文本，已核实的所有适用原始来源均未找到 | 可以定位到提取或预处理链路缺失，解释为什么后续无从匹配；不要凭此断定具体引擎、裁剪或阈值原因。 |
| 消费结构有该文本但仍未命中 | 继续对照当次文本单位、字形、符号、正则、页区关联、过滤和最终返回，不能归为提取丢失。 |
| 缓存不全、不匹配或无同版本原页 | 列出最少需补的缓存键或页截图，不宣称所有结构缺失、原稿漏写或 OCR 缺陷。 |

例：`2026AZ112711407` 第 23 页截止脚注在 MuPDF 第 60 行完整存在，Paddle OCR、原始 PPT 结构及审核消费的 PPT 树均缺该行。专项分支只查 PPT 结构且未回退，所以会报缺少标注。比较时只读取第 23 页，勿把另页相同文字当作本页证据。
