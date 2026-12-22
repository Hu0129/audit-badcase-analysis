# 极端用语审核诊断说明

这是实现链路的阅读指南，不是已批准的禁用词表或业务规则。

常见节点：`ExtremeKeywordAudit`、`AbstractTweetStrategy`、`ProfessionalMedicalCommunicationTweetStrategy`、`ExtremeWordStrategy`。审核分支会受材料类型、文件类型和业务枚举影响。

依次核对：段落候选命中 -> 句子拆分/筛选 -> 枚举分派 -> 实际 AI 输入 sentence 与 extreme_word -> 模型返回 -> 业务过滤/去重 -> 输出转换和定位。

- 段落命中不代表每个拆出的句子都包含关键词。需要比较实际 `sentence` 字段，不用 page_content 代替。
- AI 以“指定词不在句子中”为由返回 false/null，只能解释该次输入，不能解释包含关键词的另一句。
- 有 dispatch 而未见 before/after AI call，只能报告“缺少对应调用证据”。可能由本地规则、缓存、过滤或日志缺失造成，不能凭空决定是哪一项。
- 指定词的变体、药品相关性、引文限定、脚注、适用人群、夸大判断等必须以当前需求为准。不能把含词等同于违规。
- 输出为空时追踪问题数量在策略、去重和转换各阶段的变化，避免把定位失败误认为前置识别失败。

优先补充：具体关键词、完整原句、原文件页码、材料分类、当前规则版本和含脚注的页面截图。
