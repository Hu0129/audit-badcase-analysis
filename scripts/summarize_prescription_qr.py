#!/usr/bin/env python3
"""Summarize QR prescription evidence from a local task.ndjson, without dumping log bodies."""

import argparse
from collections import Counter, defaultdict
import json
import math
from pathlib import Path
import re
import sys

from analyze_logs import scrub
from extract_task_scope import TASK_BUDGET
from evidence_manifest import load_integrity

POINTS = {"product-audit-case-concise-prescription-reminder", "CONCISE_PRESCRIPTION_REMINDER",
          "简明处方提醒", "识别简明处方提醒", "简明处方"}
CROP = re.compile(r"【推文-阶段2b】段落page=(\d+)区域\[[^\]]+\]裁剪\[([^\]]+)\]条码检测:\s*(.*)")
FORMAT = re.compile(r"(?:命中二维码\(|命中一维条码[（(])([A-Z0-9_]+)")
FONT = re.compile(r"PDType0Font.*Could not get ([\w.-]+) UC2 map for font ([^\s]+)")
AUDIT_ID = re.compile(r"(?im)^\s*Request ID:\s*([\w-]{1,80})")
CANDIDATES = {
    "text_2a": re.compile(r"阶段2a】文本候选单元总数[：:]\s*(\d+)"),
    "image_2b": re.compile(r"阶段2b】图片候选单元总数[：:]\s*(\d+)"),
    "qr_block_2c": re.compile(r"阶段2c】二维码块候选单元总数[：:]\s*(\d+)"),
}
SIGNALS = {
    "branch": re.compile(r"qrOnly\s*=|【推文】简明处方内容判断开始|二维码检测方式"),
    "cache": re.compile(r"缓存(读取为空|读取成功【(PdfId|MupdfLine)】)|"
                        r"【Case缓存】获取成功.*cacheType=CASE_(TWEET|PADDLE_PPT_STRUCT)|"
                        r"Block和MuPdf解析都为空"),
    "candidates": re.compile(r"候选单元总数|【二维码块识别】|【推文-阶段2c】|【QR邻域VL】"),
    "mapping": re.compile(r"创建 PrescriptionChapterInfo|映射完成|按优先规则让位"),
    "location": re.compile(r"行级定位.*(?:ranges为空|重试LLM|已移除|从productsInPrescription移除|"
                           r"跳过LLM)|使用段落bbox"),
    "rule_1": re.compile(r"【规则1结果】"),
    "rule_4": re.compile(r"【规则4结果】"),
    "rules": re.compile(r"【规则[1-9]\d*结果】|待审核文件问题总数量"),
    "sdk_retry_log": re.compile(r"Retry attempts have been exhausted\."),
}


def brief(value, limit=150):
    return scrub(value.replace("\r", " ").replace("\n", " "))[:limit] if isinstance(value, str) else None


def box(values):
    if (not isinstance(values, (list, tuple)) or len(values) != 4
            or any(type(value) not in (int, float) or (isinstance(value, float) and not math.isfinite(value))
                   for value in values)
            or values[0] >= values[2] or values[1] >= values[3]):
        return None
    return list(values)


def intersects(left, right):
    return (left[0] < right[2] and right[0] < left[2]
            and left[1] < right[3] and right[1] < left[3])


def covers(outer, inner):
    return (outer[0] <= inner[0] and outer[1] <= inner[1]
            and outer[2] >= inner[2] and outer[3] >= inner[3])


def distance(left, right):
    return (max(left[0] - right[2], right[0] - left[2], 0)
            + max(left[1] - right[3], right[1] - left[3], 0))


def model_result(text):
    _, sep, body = text.partition("\n===== GPT START")
    if not sep:
        return None
    end = body.rfind("\n===== GPT END")
    if end != -1:
        body = body[:end]
    call = AUDIT_ID.search(body[:800])
    result = {"call_id": call.group(1) if call else None, "result": "unavailable"}
    _, marker, reply = body.rpartition("\nassistant message:")
    if end == -1:
        return result
    if not marker:
        return dict(result, result="null") if body.rstrip().endswith(
            "\nchat completions response is null.") else result
    reply = reply.strip()
    reply = re.sub(r"\A```(?:json)?\s*|\s*```\Z", "", reply, flags=re.IGNORECASE)
    if reply == "chat completions response is null.":
        return dict(result, result="null")
    try:
        payload = json.loads(reply)
    except (ValueError, RecursionError):
        return dict(result, result="not_structured")
    if isinstance(payload, list):
        positives = [row for row in payload if isinstance(row, dict) and row.get("is_prescription_block") is True]
        return dict(result, result="array", items=len(payload), positive_count=len(positives),
                    positives=[{"unit": brief(row.get("position"), 45), "type": brief(row.get("prescription_type"), 40)}
                               for row in positives[:3]])
    if isinstance(payload, dict):
        if isinstance(payload.get("ranges"), list):
            return dict(result, result="ranges", range_count=len(payload["ranges"]))
        score = payload.get("score")
        if type(score) in (int, float) and (type(score) is int or math.isfinite(score)):
            return dict(result, result="score", score=payload["score"], reason=brief(payload.get("reasoning")))
    return dict(result, result="json")


def response_summary(text, task):
    if "\n>>> RESPONSE <<<" not in text:
        return None
    status = re.search(r"(?m)^Status:\s*(\d{3})\b", text)
    for row in text.splitlines():
        if not row.startswith("{"):
            continue
        try:
            envelope = json.loads(row)
        except (ValueError, RecursionError):
            continue
        data = envelope.get("data") if isinstance(envelope, dict) else None
        if not isinstance(data, dict) or data.get("task_id") != task:
            continue
        output = data.get("output")
        findings = []
        count = None
        if isinstance(output, list):
            count = 0
            for page in output:
                if not isinstance(page, dict) or not isinstance(page.get("findings"), list):
                    count = None
                    break
                for finding in page["findings"]:
                    count += 1
                    if isinstance(finding, dict) and len(findings) < 4:
                        number = page.get("page_number")
                        findings.append({"page": number if type(number) is int else None,
                                         "tips": brief(finding.get("tips"))})
        errors = data.get("errorMessages")
        return {"request_id": brief(data.get("request_id"), 80),
                "http_status": int(status.group(1)) if status else None,
                "code": brief(envelope.get("code"), 25), "finding_count": count, "findings": findings,
                "error_count": len(errors) if isinstance(errors, list) else None}
    return {"http_status": int(status.group(1)) if status else None, "body_verified": False}


def tweet_region(text, page, target, limit):
    payload = json.loads(text)
    paragraphs = payload.get("paragraphsAnalysis") if isinstance(payload, dict) else None
    if not isinstance(paragraphs, list):
        return {"parsed": False}
    result = {"paragraph_count": len(paragraphs), "with_image_refs": 0}
    hits = []
    matched = 0
    for paragraph in paragraphs:
        if not isinstance(paragraph, dict):
            continue
        refs = paragraph.get("imageReferences")
        result["with_image_refs"] += bool(refs)
        if target is None:
            continue
        matched_box = None
        for sentence in paragraph.get("sentences") or []:
            if not isinstance(sentence, dict):
                continue
            for point in sentence.get("positions") or []:
                if not isinstance(point, dict) or point.get("pageNumber") != page:
                    continue
                coords = box([point.get(key) for key in ("x1", "y1", "x2", "y2")])
                if coords and intersects(coords, target):
                    matched_box = coords
                    break
            if matched_box:
                break
        if matched_box:
            matched += 1
            if len(hits) < limit:
                hits.append({"id": brief(paragraph.get("paragraphId"), 45), "bbox": matched_box,
                             "types": [brief(x, 30) for x in (paragraph.get("blockTypes") or [])[:3]],
                             "labels": [brief(x, 40) for x in (paragraph.get("blockLabels") or [])[:3]],
                             "has_image_refs": bool(refs), "text": brief(paragraph.get("blockText"), 90)})
    if target is not None:
        result.update(overlapping_paragraphs=matched, sample=hits)
    return result


def summarize(index, task, line_range=None, target=None, limit=2, source_file=None):
    index = Path(index).resolve()
    package = load_integrity(index, task)

    counters = Counter()
    levels = Counter()
    groups = defaultdict(lambda: {"count": 0, "first": [], "last": None})
    outcomes = Counter()
    attempts = []
    closest = []
    font_groups = {}
    candidate_counts = {}
    request_ids = set()
    sources = set()
    page, target_box = (target[0], list(target[1:])) if target else (None, None)

    def add(name, anchor, **value):
        entry = dict(anchor, **value)
        group = groups[name]
        group["count"] += 1
        if len(group["first"]) < limit:
            group["first"].append(entry)
        group["last"] = entry

    before = index.stat()
    with index.open("rb") as handle:
        while True:
            raw = handle.readline(TASK_BUDGET + 1)
            if not raw:
                break
            if len(raw) > TASK_BUDGET:
                raise ValueError("Oversized index row.")
            row = json.loads(raw)
            counters["index_records"] += 1
            if not isinstance(row, dict) or not {"file", "physical_line", "text"} <= row.keys():
                raise ValueError("Expected a task evidence index; run extract_task_scope.py first.")
            if (row.get("task") != task or (row.get("point") or row.get("service")) not in POINTS
                    or row.get("context_only") or row.get("ownership") == "unresolved_candidate"):
                continue
            if source_file and Path(row["file"]).resolve() != Path(source_file).resolve():
                continue
            sources.add(row["file"])
            if line_range and not source_file and len(sources) > 1:
                raise ValueError("A multi-file line range requires --source-file.")
            line = row["physical_line"]
            if line_range and not line_range[0] <= line <= line_range[1]:
                continue
            counters["point_records"] += 1
            level = row.get("level")
            levels[level or "unleveled"] += 1
            text = row["text"]
            head = text.partition("\n")[0]
            anchor = {"file": row["file"], "line": line}
            if type(row.get("byte_offset")) is int:
                anchor["byte_offset"] = row["byte_offset"]
            if row.get("export_line_hint") is not None:
                anchor["export_line_hint"] = row["export_line_hint"]

            if "\nContent Parameters (BASE):" in text[:400]:
                request = AUDIT_ID.search(text[:1800])
                request_id = request.group(1) if request else None
                if request_id:
                    request_ids.add(request_id)
                add("audit_entry", anchor, request_id=request_id, time=row.get("time"))

            if "tweet-analysis:" in head:
                try:
                    add("tweet_structure", anchor, **tweet_region(
                        head.split("tweet-analysis:", 1)[1], page, target_box, limit))
                except (ValueError, TypeError, RecursionError):
                    add("tweet_structure", anchor, parsed=False)
                continue

            crop = CROP.search(head)
            if crop:
                try:
                    rect = box([int(v) for v in crop.group(2).split(",")])
                except ValueError:
                    rect = None
                status = crop.group(3)
                hit = FORMAT.search(status)
                outcome = hit.group(1) if hit else (
                    "miss" if status.startswith("未命中") else
                    "2d_hit_unspecified" if status.startswith("命中二维码") else "other")
                outcomes[outcome] += 1
                crop_page = int(crop.group(1))
                entry = dict(anchor, page=crop_page, bbox=rect, outcome=outcome)
                if len(attempts) < limit:
                    attempts.append(entry)
                if status.startswith("命中二维码"):
                    add("crop_2d_hit", anchor, page=crop_page, bbox=rect, outcome=outcome)
                if target and crop_page == page:
                    counters["crop_on_target_page"] += 1
                    if rect is None:
                        counters["invalid_target_page_crops"] += 1
                    elif covers(rect, target_box):
                        add("target_cover", anchor, bbox=rect, outcome=outcome)
                    elif intersects(rect, target_box):
                        add("target_partial", anchor, bbox=rect, outcome=outcome)
                    elif limit:
                        closest.append((distance(rect, target_box), line, entry))
                        closest.sort(key=lambda value: value[:2])
                        del closest[limit:]
                continue

            font = FONT.search(head) if level == "WARN" else None
            if font:
                counters["font_warning"] += 1
                counters["font_warning_lines"] += row.get("end_line", line) - line + 1
                key = (font.group(1), font.group(2))
                if key in font_groups or len(font_groups) < limit:
                    group = font_groups.setdefault(key, dict(anchor, cmap=brief(key[0], 70),
                                                            font=brief(key[1], 70), count=0))
                    group.update(count=group["count"] + 1, last_line=line)
                continue

            if ">>> RESPONSE <<<" in text[:450]:
                response = response_summary(text, task)
                if response:
                    if response.get("request_id"):
                        request_ids.add(response["request_id"])
                    add("response", anchor, **response)
                continue

            result = model_result(text)
            if result:
                add("model_result", anchor, **result)
                continue
            message = re.split(r"\s*:\d+\s*:\s*", head, maxsplit=1)[-1]
            for name, pattern in CANDIDATES.items():
                count = pattern.search(message)
                if count:
                    candidate_counts[name] = dict(anchor, count=int(count.group(1)))
            for name, pattern in SIGNALS.items():
                if pattern.search(message):
                    add(name, anchor, note=brief(message))
            if level in ("WARN", "ERROR"):
                kind = "business_error" if re.search(r"【规则\d+结果】不通过", message) else level.lower()
                add(kind, anchor, note=brief(message))

    after = index.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError("Evidence index changed during search.")
    for group in groups.values():
        if not limit or group["last"] in group["first"]:
            del group["last"]
    observed_runs = max(len(request_ids), groups.get("audit_entry", {}).get("count", 0),
                        groups.get("response", {}).get("count", 0))
    return {"task": task, "file": next(iter(sources)) if len(sources) == 1 else None,
            "files": sorted(sources), "line_range": line_range, "package": package,
            "counts": dict(counters), "levels": dict(levels), "possible_multiple_runs": observed_runs > 1,
            "candidate_counts_last_seen": candidate_counts,
            "crop_2b": {"outcomes": dict(outcomes), "sample": attempts, "target": target,
                        "nearest_nonoverlapping": [entry for _, _, entry in closest]},
            "font_groups": list(font_groups.values()), "signals": dict(groups)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("index", type=Path, help="Existing task.ndjson, not the raw log.")
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--line-range", type=int, nargs=2, metavar=("FIRST", "LAST"))
    parser.add_argument("--source-file", help="Original log path to disambiguate a multi-file line range.")
    parser.add_argument("--target-bbox", type=int, nargs=5, metavar=("PAGE", "X1", "Y1", "X2", "Y2"),
                        help="Verified QR coordinates in PDF points from the page top left.")
    parser.add_argument("--limit", type=int, default=1,
                        help="First samples per category (0-6); last anchor and all counts retained.")
    args = parser.parse_args()
    if not 0 <= args.limit <= 6:
        parser.error("--limit must be between 0 and 6.")
    if args.target_bbox and (args.target_bbox[0] < 1 or not box(args.target_bbox[1:])):
        parser.error("--target-bbox needs a positive page and ordered corners.")
    if args.line_range and not 1 <= args.line_range[0] <= args.line_range[1]:
        parser.error("--line-range requires two ordered positive lines.")
    try:
        result = summarize(args.index, args.task_id, args.line_range, args.target_bbox, args.limit, args.source_file)
    except (OSError, ValueError, TypeError, RecursionError) as error:
        parser.exit(2, f"{error}\n")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
