#!/usr/bin/env python3
"""Read-only, dependency-free triage of downloaded Java medical-audit logs."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from log_headers import context_tags, header_fields, strip_prefix

TIMESTAMP = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d")
LOG_NAME = re.compile(r"\.(?:txt|log|out)(?:[._-].*)?(?:\.gz)?$", re.I)
REQUEST = re.compile(r"(?m)^request id:\s*([\w-]+)\s*$")
ERROR_REQUEST = re.compile(r"completable futures request error:\s*([\w-]+)")
START_REQUEST = re.compile(r"request id:\s*([\w-]+), start chat completions request")
RETRY = re.compile(r"retry request:\s*([\w-]+)\s+count:\s*(\d+)")
PROFILES = {
    "privacy": ("personal-privacy", "PERSONAL_PRIVACY"),
    "extreme-language": ("extreme", "IDENTIFY_EXTREME_LANGUAGE_REMINDER"),
    "concise-prescription": ("concise-prescription", "CONCISE_PRESCRIPTION_REMINDER"),
}
MAX_LINE = 8 * 1024 * 1024
MAX_FILE = 128 * 1024 * 1024
MAX_TOTAL = 512 * 1024 * 1024
VERSION = "0.1.0"


def scrub(text: str) -> str:
    text = re.sub(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]+=*", "Bearer [REDACTED]", text)
    text = re.sub(r"(?m)(?i:authorization|cookie|set-cookie)\s*:\s*[^\r\n]+",
                  lambda m: m.group(0).split(":", 1)[0] + ": [REDACTED]", text)
    text = re.sub(r'(?i)("(?:authorization|cookie|access_token|api_key|password)"\s*:\s*")[^"]*',
                  r'\1[REDACTED]', text)
    text = re.sub(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b", "[REDACTED_JWT]", text)
    text = re.sub(r"(?i)([?&](?:signature|security-token|access_token|x-oss-signature|"
                  r"x-oss-security-token|ossaccesskeyid|sig)=)[^\s&#\"']+", r"\1[REDACTED]", text)
    return re.sub(r"data:image/[^;\s]+;base64,[A-Za-z0-9+/=]+", "[REDACTED_IMAGE_DATA]", text)


def sanitize(value):
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, dict):
        return {k: sanitize(v) for k, v in value.items()}
    if isinstance(value, list):
        return [sanitize(v) for v in value]
    return value


def compact(value, limit=1500):
    if isinstance(value, str):
        clean = scrub(value)
        return clean[:limit] + (" [truncated]" if len(clean) > limit else "")
    if isinstance(value, dict):
        return {k: compact(v, limit) for k, v in list(value.items())[:30]}
    if isinstance(value, list):
        return [compact(v, limit) for v in value[:30]]
    return value


def json_at_lines(text):
    decoder = json.JSONDecoder()
    for match in re.finditer(r"(?m)^\s*(?=[{\[])", text):
        try:
            value, _ = decoder.raw_decode(text[match.end():])
            yield value
        except (ValueError, RecursionError):
            continue


@dataclass
class Entry:
    path: str
    line: int
    end_line: int
    time: str = ""
    service: str = ""
    level: str = ""
    context: str = ""
    thread: str = ""
    message: str = ""
    lines: list[str] = field(default_factory=list)
    task: str = ""
    point: str = ""
    ownership: str = "unknown"
    order: int = 0

    @property
    def text(self):
        return "\n".join(self.lines)

    def location(self, marker=None):
        offset = 0
        if marker:
            position = self.text.find(marker)
            if position >= 0:
                offset = self.text[:position].count("\n")
        return {"path": self.path, "line": self.line + offset, "end_line": self.end_line}


def sources(paths):
    found = set()
    for raw in paths:
        path = Path(raw).resolve()
        if not path.exists():
            raise ValueError(f"Input does not exist: {path}")
        if path.is_dir():
            found.update(p for p in path.rglob("*") if p.is_file() and not p.is_symlink() and LOG_NAME.search(p.name))
        elif path.is_file() and LOG_NAME.search(path.name):
            found.add(path)
        else:
            raise ValueError(f"Unsupported input (use txt/log/out, rotated files, or gz): {path}")
    if not found:
        raise ValueError("No supported log files found.")
    return sorted(found)


def read_logs(paths, encoding="utf-8-sig"):
    entries, manifest, warnings = [], [], []
    total, duplicates = 0, 0
    fingerprints = {}
    for path in sources(paths):
        if path.stat().st_size > MAX_FILE:
            raise ValueError(f"Input file is too large: {path}; split the logs first.")
        digest_builder = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest_builder.update(chunk)
        digest = digest_builder.hexdigest()
        opener = gzip.open if path.suffix.lower() == ".gz" else open
        current, size, count = None, 0, 0

        def finish():
            nonlocal duplicates
            if current is None:
                return
            fingerprint = hashlib.sha256(current.text.encode("utf-8")).hexdigest()
            if fingerprint in fingerprints and fingerprints[fingerprint] != str(path):
                duplicates += 1
                return
            fingerprints[fingerprint] = str(path)
            entries.append(current)

        with opener(path, "rb") as handle:
            while True:
                raw = handle.readline(MAX_LINE + 1)
                if not raw:
                    break
                count += 1
                size += len(raw)
                total += len(raw)
                if len(raw) > MAX_LINE or size > MAX_FILE or total > MAX_TOTAL:
                    raise ValueError(f"Input safety limit exceeded at {path}:{count}; split the logs first.")
                try:
                    line = raw.decode(encoding).rstrip("\r\n")
                except UnicodeError as exc:
                    raise ValueError(f"Cannot decode {path}:{count}; specify --encoding (e.g. gb18030).") from exc
                if "\x00" in line:
                    raise ValueError(f"NUL bytes in {path}:{count}; check input format or --encoding.")
                fields = header_fields(line)
                if fields or TIMESTAMP.match(strip_prefix(line)[0]):
                    finish()
                    if not fields:
                        warnings.append(f"Unrecognized/truncated log header: {path}:{count}")
                    current = Entry(str(path), count, count, **fields, lines=[line])
                elif current:
                    current.lines.append(line)
                    current.end_line = count
            finish()
        manifest.append({"path": str(path), "sha256": digest, "lines": count,
                         "decoded_bytes": size, "compressed": path.suffix.lower() == ".gz"})
    entries.sort(key=lambda e: (e.time.replace(",", "."), e.path, e.line))
    owners = {}
    for number, entry in enumerate(entries):
        entry.order = number
        tags = context_tags(entry.context)
        entry.point = tags["point"] or ""
        if tags["task"]:
            entry.task = tags["task"]
            entry.ownership = "explicit_task_id"
        elif ">>> START REQUEST <<<" in entry.text or ">>> RESPONSE <<<" in entry.text:
            for obj in json_at_lines(entry.text):
                if isinstance(obj, dict):
                    payload = obj.get("data", obj)
                    if isinstance(payload, dict) and isinstance(payload.get("task_id"), str):
                        entry.task = payload["task_id"].split("->", 1)[0]
                        entry.ownership = "http_payload"
                        break
        key = (entry.service, entry.thread)
        if entry.task:
            owners[key] = (entry.task, entry.time)
        elif not entry.context and entry.thread and key in owners:
            task, time = owners[key]
            age = (datetime.fromisoformat(entry.time.replace(",", ".")) -
                   datetime.fromisoformat(time.replace(",", "."))).total_seconds()
            if 0 <= age <= 300:
                entry.task, entry.ownership = task, "same_thread_within_300s"
    return entries, manifest, {"warnings": warnings, "duplicate_records_removed": duplicates}


def run_ids(entries):
    ids = set()
    for entry in entries:
        if "Content Parameters (BASE):" in entry.text:
            ids.update(re.findall(r"(?m)^\s*Request ID:\s*([\w-]+)", entry.text))
        if ">>> START REQUEST <<<" in entry.text or ">>> RESPONSE <<<" in entry.text:
            for obj in json_at_lines(entry.text):
                if isinstance(obj, dict):
                    payload = obj.get("data", obj)
                    if isinstance(payload, dict) and payload.get("request_id"):
                        ids.add(str(payload["request_id"]))
    return sorted(ids)


def inventory(entries):
    groups = {}
    for entry in entries:
        if entry.task:
            groups.setdefault((entry.task, entry.service), []).append(entry)
    return [{"task_id": task, "service": service, "records": len(group),
             "first_time": group[0].time, "last_time": group[-1].time,
             "run_ids": run_ids(group)} for (task, service), group in sorted(groups.items())]


def input_summary(value):
    if isinstance(value, dict):
        keys = ("extreme_word", "sentence", "page_number", "page", "task_id")
        result = {key: value[key] for key in keys if key in value}
        if isinstance(value.get("sentence"), str) and isinstance(value.get("extreme_word"), str):
            result["sentence_contains_keyword"] = value["extreme_word"] in value["sentence"]
            result["context_contains_keyword"] = value["extreme_word"] in str(value.get("page_content", ""))
        return compact(result, 16000)
    if isinstance(value, list):
        paragraphs = [v for v in value if isinstance(v, dict)]
        chapters = {str(v.get("position_info", {}).get("chapter_id")) for v in paragraphs
                    if isinstance(v.get("position_info"), dict) and v["position_info"].get("chapter_id")}
        pages = {p for v in paragraphs if isinstance(v.get("associated_pages"), list)
                 for p in v["associated_pages"] if isinstance(p, int)}
        return {"chapter_ids": sorted(chapters), "pages": sorted(pages), "paragraph_count": len(paragraphs)}
    return {}


def parse_attempt(entry):
    request = REQUEST.search(entry.text)
    if "===== GPT START" not in entry.text or not request:
        return None
    complete = "===== GPT END" in entry.text
    user = entry.text.partition("user message:")[2]
    user = re.split(r"(?m)^(?:assistant message:|response format:|chat completions response is null\.)", user)[0]
    inputs = next(json_at_lines(user), None)
    assistant = entry.text.partition("assistant message:")[2].partition("===== GPT END")[0]
    output = next(json_at_lines(assistant), None)
    if not complete:
        state = "incomplete"
    elif "chat completions response is null." in entry.text or assistant.strip() in ("null", "None"):
        state = "null"
    else:
        state = "present" if isinstance(output, (dict, list)) else "unparsed"
    return {"request_id": request.group(1), "time": entry.time, "order": entry.order,
            "state": state, "input": input_summary(inputs), "output": compact(output),
            "evidence": entry.location("request id:"),
            "input_evidence": entry.location("user message:"),
            "output_evidence": entry.location("assistant message:")}


def api_response(entry):
    if ">>> RESPONSE <<<" not in entry.text:
        return None
    for obj in json_at_lines(entry.text):
        if isinstance(obj, dict) and isinstance(obj.get("data"), dict):
            payload = obj["data"]
            status = re.search(r"(?m)^Status:\s*(\d+)", entry.text)
            return {"time": entry.time, "order": entry.order, "http_status": int(status.group(1)) if status else None,
                    "code": obj.get("code"), "success": obj.get("success"),
                    "output_count": len(payload["output"]) if isinstance(payload.get("output"), list) else None,
                    "error_messages": compact(payload.get("errorMessages")), "evidence": entry.location('"code"')}
    return None


def call_state(call, before=None):
    states = [(a["order"], a["state"]) for a in call["attempts"] if before is None or a["order"] <= before]
    states += [(e["order"], "error") for e in call["errors"] if before is None or e["order"] <= before]
    if not states:
        return "unknown"
    latest = max(states)[1]
    if latest == "present":
        return "recovered" if any(state in ("null", "error") for _, state in states) else "completed"
    return "unresolved" if latest in ("null", "error") else "unknown"


def analyze_service(entries, case):
    service = entries[0].service
    calls, decisions, dispatches, before_calls, findings = {}, [], [], [], []
    responses = []

    def call_for(request):
        return calls.setdefault(request, {"request_id": request, "attempts": [], "errors": [], "starts": [], "retries": []})

    for entry in entries:
        attempt = parse_attempt(entry)
        if attempt:
            call_for(attempt["request_id"])["attempts"].append(attempt)
            if attempt["input"].get("sentence_contains_keyword") is False:
                findings.append({"type": "keyword_sentence_mismatch", "certainty": "observed_input_mismatch",
                                 "summary": "送审 sentence 不含指定关键词；不能用该次返回解释另一条含词句子的合规性。",
                                 "request_id": attempt["request_id"], "evidence": [attempt["input_evidence"], attempt["output_evidence"]]})
        for pattern, field_name in ((ERROR_REQUEST, "errors"), (START_REQUEST, "starts"), (RETRY, "retries")):
            match = pattern.search(entry.message)
            if match:
                event = {"time": entry.time, "order": entry.order, "evidence": entry.location()}
                if field_name == "retries":
                    event["count"] = int(match.group(2))
                call_for(match.group(1))[field_name].append(event)
        response = api_response(entry)
        if response:
            responses.append(response)
        if "presenter-exclude" in entry.message:
            decisions.append({"kind": "presenter_exclusion", "time": entry.time,
                              "detail": compact(entry.message), "evidence": entry.location()})
        elif "图片隐私信息提取结果：" in entry.message:
            obj = next(json_at_lines(entry.message.split("图片隐私信息提取结果：", 1)[1]), None)
            if isinstance(obj, dict) and obj.get("has_private_info") is False and any(w in str(obj.get("reason", "")) for w in ("模板", "虚构", "示例")):
                decisions.append({"kind": "model_template_exclusion", "time": entry.time,
                                  "detail": compact(obj), "evidence": entry.location()})
        if "简明处方审核通过" in entry.message:
            decisions.append({"kind": "prescription_rule_branch", "time": entry.time,
                              "detail": compact(entry.message), "evidence": entry.location()})
        dispatch = re.search(r"doProcess dispatch, key=(.*?), enum=([^,]+), sentence=(.*)", entry.message)
        if dispatch:
            dispatches.append({"keyword": dispatch.group(1), "sentence": dispatch.group(3), "evidence": entry.location()})
        before_call = re.search(r"before AI call, extremeWord=(.*?), text=(.*?)(?:, productNames=|$)", entry.message)
        if before_call:
            before_calls.append((before_call.group(1), before_call.group(2)))
    final = responses[-1] if responses else None
    unresolved = []
    for call in calls.values():
        call["state"] = call_state(call)
        call["attempt_count"] = max(len(call["attempts"]), len(call["starts"]))
        call["state_at_final_response"] = call_state(call, final["order"]) if final else "unknown"
        if call["state_at_final_response"] == "unresolved":
            unresolved.append(call)
    successful = final and (final["success"] is True or final["success"] is None and final["code"] == "00000")
    if successful and final["http_status"] == 200 and final["error_messages"] == [] and unresolved:
        findings.append({"type": "unresolved_ai_hidden_by_success", "certainty": "confirmed_in_supplied_logs",
                         "summary": "部分 AI 调用失败且未见成功补审，但审核接口仍返回成功、错误列表为空；存在审核不完整未透出的风险，尚不能证明实际漏报。",
                         "request_ids": [c["request_id"] for c in unresolved],
                         "evidence": [c["errors"][-1]["evidence"] if c["errors"] else c["attempts"][-1]["evidence"] for c in unresolved] + [final["evidence"]]})
    for dispatch in dispatches:
        key, sentence = dispatch["keyword"], dispatch["sentence"]
        normalized = " ".join(sentence.split())
        if key not in sentence:
            continue
        matched = any(k == key and " ".join(s.split()) == normalized for k, s in before_calls)
        matched |= any(a["input"].get("extreme_word") == key and " ".join(str(a["input"].get("sentence", "")).split()) == normalized
                       for c in calls.values() for a in c["attempts"])
        if not matched:
            findings.append({"type": "dispatch_without_ai_evidence", "certainty": "needs_branch_or_log_verification",
                             "summary": "含词句子有分派记录，但未见匹配的 AI 调用证据；需核对本地规则、过滤、缓存或日志完整性，不能直接认定跳过。",
                             "keyword": key, "sentence": compact(sentence), "evidence": [dispatch["evidence"]]})
    query = case.get("query", "")
    hits = [{"time": e.time, "evidence": e.location(query), "excerpt": compact(e.text[max(0, e.text.find(query)-100):e.text.find(query)+600], 800)}
            for e in entries if query and query in e.text][:30]
    page = case.get("page")
    page_hits = []
    if page:
        explicit_page = re.compile(rf"第\s*{page}\s*页|\bpage\s*[=:]\s*{page}(?!\d)", re.I)
        json_page = re.compile(rf'"(?:page_number|pageNumber|reference_page)"\s*:\s*{page}(?!\d)')
        for entry in entries:
            explicit = explicit_page.search(entry.message)
            match = explicit or json_page.search(entry.text)
            if match:
                position = entry.text.find(match.group(0))
                page_hits.append({"kind": "explicit_log_page" if explicit else "structured_page_candidate",
                                  "time": entry.time, "evidence": entry.location(match.group(0)),
                                  "excerpt": compact(entry.text[max(0, position-80):position+450], 600)})
    return {"service": service, "run_ids": run_ids(entries), "first_time": entries[0].time,
            "last_time": entries[-1].time, "has_run_start": any("Content Parameters (BASE):" in e.text for e in entries),
            "coverage": "start_and_response_observed_not_proof_of_full_collection" if final and any("Content Parameters (BASE):" in e.text for e in entries) else "partial_or_unknown",
            "final_response": final, "calls": list(calls.values()), "findings": findings,
            "observed_decisions": decisions, "query_hits": hits,
            "query_warning": "检索词未匹配原文；反馈叙述不等于原文，不能据此认定内容未出现。请提取姓名、关键词或原句再检索。" if query and not hits else None,
            "page_focus": {"requested_page": page, "candidate_count": len(page_hits), "evidence": page_hits[:20],
                           "limitation": "页码命中仅为候选证据；多页章节不等于图片页码。未带页码的调用仍保留，不能自动排除或归到该页。"},
            "incomplete_model_blocks": sum(a["state"] == "incomplete" for c in calls.values() for a in c["attempts"])}


def evidence_link(location):
    path = Path(location["path"]).as_posix()
    return f"[原文 L{location['line']}](<{path}:{location['line']}>)"


def render_report(result):
    case = result["case"]
    rows = ["# 审核日志离线预诊断", "", f"任务：`{case['task_id']}`", "",
            "本报告来自本地脚本的技术证据整理，不是需求合规裁决。业务规则/版本未核实前，不把实现日志当作正式要求。",
            "原日志未修改；副本已做凭据模式脱敏，但医学内容和姓名不保证已去隐私。时间保留日志原值，时区未推断。", "",
            "## Case 反馈", ""]
    for field_name in ("audit_point", "feedback", "query", "page", "expected", "actual"):
        rows.append(f"- {field_name}: {compact(case.get(field_name) or '未提供')}")
    rows += ["", "## 输入及完整性", ""]
    rows.append(f"- 解析器版本：{result['tool']['version']}；源码 SHA256 `{result['tool']['script_sha256']}`。")
    rows.extend(f"- `{item['path']}`：{item['lines']} 行，SHA256 `{item['sha256']}`" for item in result["sources"])
    rows.append(f"- 重复记录去重：{result['scan']['duplicate_records_removed']}；这不证明采集范围完整。")
    rows.extend(f"- 注意：{w}" for w in result["scan"]["warnings"][:20])
    for service in result["services"]:
        rows += ["", f"## {service['service']}", "", f"- 批次 Request ID：{', '.join(service['run_ids']) or '未知'}",
                 f"- 已观察范围：{service['first_time']} 至 {service['last_time']}",
                 f"- 完整性：{service['coverage']}；不完整模型块：{service['incomplete_model_blocks']}"]
        final = service["final_response"]
        if final:
            rows.append(f"- 最终接口：HTTP {final['http_status']}，success={final['success']}，output_count={final['output_count']}，errorMessages={json.dumps(final['error_messages'], ensure_ascii=False)}；{evidence_link(final['evidence'])}")
        else:
            rows.append("- 未见最终接口响应，不能断言任务最终成功、失败或一直卡住。")
        if service["page_focus"]["requested_page"]:
            focus = service["page_focus"]
            rows += ["", "### 反馈页候选证据", "", f"第 {focus['requested_page']} 页：{focus['candidate_count']} 个候选记录。{focus['limitation']}", ""]
            for hit in focus["evidence"]:
                rows.append(f"- {hit['kind']}，{evidence_link(hit['evidence'])}：{hit['excerpt'].replace(chr(10), ' ')}")
        rows += ["", "### 技术发现", ""]
        if not service["findings"]:
            rows.append("未触发内置技术检查；不代表业务正确、无漏审或日志已完整覆盖。")
        for finding in service["findings"]:
            rows.append(f"- **{finding['type']}**（{finding['certainty']}）：{finding['summary']} " + "、".join(evidence_link(e) for e in finding["evidence"]))
        rows += ["", "### AI 调用", "", "| 请求 ID | 已观察尝试数 | 重试记录数 | 最终响应时状态 | 日志内最新状态 |", "| --- | --- | --- | --- | --- |"]
        for call in service["calls"]:
            rows.append(f"| `{call['request_id']}` | {call['attempt_count']} | {len(call['retries'])} | {call['state_at_final_response']} | {call['state']} |")
        rows += ["", "### 已观察业务决策", "", "以下仅是实现/模型的选择，不是已经确认的需求豁免或内容真实性。", ""]
        for decision in service["observed_decisions"]:
            detail = json.dumps(decision["detail"], ensure_ascii=False) if isinstance(decision["detail"], dict) else decision["detail"]
            rows.append(f"- {decision['kind']}：{detail}；{evidence_link(decision['evidence'])}")
        rows += ["", "### 问题文本命中位置", ""]
        if service["query_warning"]:
            rows.append(service["query_warning"])
        for hit in service["query_hits"]:
            rows.append(f"- {hit['time']}，{evidence_link(hit['evidence'])}：{hit['excerpt'].replace(chr(10), ' ')}")
    rows += ["", "## 下一步", "", "结合对应审核点诊断说明及用户确认的需求版本，复核证据后生成 diagnosis.md；需要时再生成简短 bug.md。", ""]
    return scrub("\n".join(rows))


def time_arg(value):
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Use YYYY-MM-DD HH:MM:SS[.fff].") from exc
    if parsed.tzinfo:
        raise argparse.ArgumentTypeError("Use the log's local timestamp without a timezone suffix.")
    return parsed.isoformat(sep=" ", timespec="milliseconds")


def select_entries(entries, task, point=None, since=None, until=None):
    selected = []
    for entry in entries:
        if entry.task != task:
            continue
        if point and point in PROFILES and PROFILES[point][0] not in entry.service:
            continue
        if point and point not in PROFILES and point not in (entry.service, entry.point):
            continue
        time = entry.time.replace(",", ".")
        if since and time < since or until and time > until:
            continue
        selected.append(entry)
    return selected


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", nargs="+")
    parser.add_argument("--list", action="store_true", help="List tasks/services without writing files.")
    parser.add_argument("--task-id")
    parser.add_argument("--audit-point", help="privacy, extreme-language, concise-prescription, or exact service name")
    parser.add_argument("--since", type=time_arg)
    parser.add_argument("--until", type=time_arg)
    parser.add_argument("--query", default="")
    parser.add_argument("--feedback", default="", help="Original feedback description; --query is literal source text.")
    parser.add_argument("--page", type=int)
    parser.add_argument("--expected", default="")
    parser.add_argument("--actual", default="")
    parser.add_argument("--encoding", default="utf-8-sig")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.since and args.until and args.since > args.until:
            raise ValueError("--since must not be later than --until.")
        if args.page is not None and args.page < 1:
            raise ValueError("--page must be 1-based and positive; confirm the page-number convention.")
        if not args.list and (not args.task_id or not args.output):
            raise ValueError("Provide --task-id and a new --output directory, or use --list first.")
        if args.output and args.output.exists():
            raise ValueError("Output directory already exists; choose a new directory to preserve earlier reports.")
        script = Path(__file__).resolve()
        skill_root = script.parents[1]
        tool = {"version": VERSION, "script_sha256": hashlib.sha256(script.read_bytes()).hexdigest(),
                "resource_sha256": {str(p.relative_to(skill_root)): hashlib.sha256(p.read_bytes()).hexdigest()
                                    for p in [skill_root / "SKILL.md", *sorted((skill_root / "references").glob("*.md"))] if p.is_file()},
                "invocation": list(argv) if argv is not None else sys.argv[1:]}
        entries, manifest, scan = read_logs(args.inputs, args.encoding)
        if args.list:
            print(json.dumps({"tasks": inventory(entries), "scan": scan, "tool": sanitize(tool)}, ensure_ascii=False, indent=2))
            return 0
        selected = select_entries(entries, args.task_id, args.audit_point, args.since, args.until)
        if not selected:
            raise ValueError("No matching task/service/time-window records; use --list to inspect inputs.")
        groups = {}
        for entry in selected:
            groups.setdefault(entry.service, []).append(entry)
        for service, group in groups.items():
            ids = run_ids(group)
            if len(ids) > 1:
                raise ValueError(f"Multiple executions of {args.task_id} in {service}: {ids}; narrow --since/--until before analysis.")
        case = {"task_id": args.task_id, "audit_point": args.audit_point, "query": args.query,
                "feedback": args.feedback, "page": args.page, "expected": args.expected, "actual": args.actual,
                "since": args.since, "until": args.until}
        result = {"schema_version": 1, "generated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(),
                  "tool": tool, "case": case, "sources": manifest, "scan": scan,
                  "services": [analyze_service(group, case) for group in groups.values()]}
        args.output.mkdir(parents=True, exist_ok=False)
        (args.output / "analysis.json").write_text(json.dumps(sanitize(result), ensure_ascii=False, indent=2), encoding="utf-8")
        (args.output / "report.md").write_text(render_report(result), encoding="utf-8")
        with (args.output / "task-log.txt").open("w", encoding="utf-8") as handle:
            for entry in selected:
                handle.write(f"\n--- SOURCE: {entry.path}:{entry.line}-{entry.end_line}; ownership={entry.ownership} ---\n")
                handle.write(scrub(entry.text) + "\n")
        print(json.dumps({"output": str(args.output.resolve()), "task_id": args.task_id,
                          "services": len(groups), "findings": sum(len(s["findings"]) for s in result["services"])}, ensure_ascii=False))
        return 0
    except (ValueError, OSError, EOFError, LookupError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
