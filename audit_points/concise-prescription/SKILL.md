# 简明处方日志分析

适用于“简明处方提醒”和 `product-audit-case-concise-prescription-reminder`。

## 特有核对链

材料/渠道/产品/载体 → `CASE_TWEET`、`CASE_PADDLE_PPT_STRUCT`、PDF、OCR → 2a 文本候选 → 2b 带图片引用段落候选 → 2c 可疑结构块候选 → PDFBox 裁剪 → ZXing 解码 → 处方载体识别 → 规则 1/4 → 产品和版本映射 → 坐标/去重 → 最终响应。

## 特殊注意

- 区分漏裁、裁到但未解码、模型未认定处方和规则不通过；
- 二维码 URL 不需要访问，ZXing 只处理裁剪图像；
- 2c 的结构块条件不能用普通汉字存在替代；
- “截图无法识别”是模型响应，不等于已证明图片模糊；
- HTTP 200 不等于所有审核单元正确完成。

## 参考

按 `references/concise-prescription.md` 先运行 `summarize_prescription_qr.py`，再补充有界证据。
