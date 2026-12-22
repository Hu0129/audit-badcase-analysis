# 个人隐私审核诊断说明

这是日志阅读指南，不是已批准的需求或医疗隐私合规结论。业务规则版本尚未提供。

## 识别链路

常见服务名：`product-audit-case-personal-privacy-info-v2`。常见节点：`PersonalPrivacyInfoAudit`、`AbstractPrivacyInfoHandler`、`PrivacyInfoPostHandler`、`ContainsPrivacyInfoOutput`、`PresenterNameUtils`。

区分章节属性判断（contains_name / name_type / page_attribute）、图片隐私提取（has_private_info / private_info_list）、白名单处理、专家或讲者署名过滤、文本隐私判断和最终审核响应。不同请求、章节、图片和模型的成功不能替代失败单元的成功。

## 证据判读

- `has_private_info=true` 或“不在白名单”并不等于最终报警；继续追踪 `presenter-exclude` 等后处理。
- `in_public_presenter_context=true` 是模型/程序标记，不是已核实的公开授权。普通医生介绍是否豁免，必须核对需求，不能仅因日志说“按业务口径排除”就判定合规。
- 图片含“模板”“示例”或“AI生成”时，模型可能排除内容。这只能证明模型的判断，不能证明所有姓名、联系方式均为虚构。
- 重试处理看同一请求 ID 的再次调用和结果，不以通用 `Retry attempts have been exhausted / tryCount=0` 单独判断失败。
- AI 重试失败且未见补审时，如果最终仍返回成功且 errorMessages 为空，报告审核完整性/异常未透出问题；不能据此断言实际漏报了某个真实隐私信息。
- 无最终响应、日志截断或只截取错误堆栈时，任务最后状态为未知。

优先补充：隐私规则的姓名豁免范围、材料类型、是否患者信息、问题页截图、同批次日志与最终响应。
