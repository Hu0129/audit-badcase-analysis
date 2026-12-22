#!/usr/bin/env python3
"""Create a reviewable draft Skill for an audit point not yet in the registry."""

import argparse
import json
import re
from pathlib import Path


def slugify(value: str) -> str:
    value = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff]+", "-", value.strip().casefold()).strip("-")
    return value or "new-audit-point"


def read_evidence(directory: Path) -> str:
    files = sorted(directory.rglob("*.md"))
    if not files:
        return "未找到 Markdown 证据文件。请人工补充日志、摘要或诊断报告。"
    chunks = []
    for path in files[:8]:
        text = path.read_text(encoding="utf-8", errors="replace")
        chunks.append(f"## {path.name}\n{text[:12000]}")
    return "\n\n".join(chunks)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--point", required=True)
    parser.add_argument("--evidence-dir", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args(argv)
    if not args.evidence_dir.is_dir():
        parser.error("evidence-dir must be an existing directory")
    slug = slugify(args.point)
    target = args.output_dir / slug
    target.mkdir(parents=True, exist_ok=False)
    evidence = read_evidence(args.evidence_dir)
    (target / "SKILL.draft.md").write_text(
        f"""# 审核点日志问题分析：{args.point}

状态：待人工确认，不是正式业务规则。

## 建议分析顺序

1. 锁定 TaskID、审核点、批次和请求/调用 ID。
2. 两遍采集任务包并核对完整性。
3. 追踪输入、候选、规则/模型、重试、过滤、去重、定位和最终响应。
4. 区分事实、推断、预期和证据不足。
5. 人工确认适用范围、豁免、输出文案和回归案例后，才合并到正式审核点 Skill。

## 学习证据摘录

{evidence}

## 人工确认项

- 业务规则来源和版本：
- 适用材料/受众/渠道/产品：
- 触发条件：
- 豁免条件：
- 预期输出：
- 异常和部分完成处理：
- 源码/配置/部署版本：
- 正例、反例和边界：
""",
        encoding="utf-8",
    )
    (target / "point.draft.json").write_text(json.dumps({
        "id": slug,
        "names": [args.point],
        "branch": f"audit-point/{slug}",
        "skill": f"audit_points/{slug}/SKILL.md",
        "status": "pending-human-review",
        "evidence_dir": str(args.evidence_dir.resolve()),
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"draft": str(target.resolve()), "status": "pending-human-review"},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
