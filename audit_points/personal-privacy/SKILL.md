# 个人隐私日志分析

适用于“个人隐私”及 `product-audit-case-personal-privacy-info-v2`。

## 特有核对链

请求与材料属性 → 章节属性判断 → OCR/结构化文本/图片隐私候选 → `has_private_info` / `private_info_list` → 白名单 → 专家/讲者署名过滤 → 文本/图片后处理 → retry → 最终响应。

## 特殊注意

- `has_private_info=true` 不等于最终报警；
- `in_public_presenter_context=true` 是实现观察，不是业务授权；
- 模型认为“模板/示例/AI生成”只说明模型判断，不能证明全部内容虚构；
- 重试必须按同一 request ID 追踪；
- AI 失败但接口成功且无 errorMessages 时，报告审核完整性风险，不直接断言具体漏报。

## 参考

读取 `references/personal-privacy.md` 和 `references/source-navigation.md`，业务规则未提供时输出“未确认”。
