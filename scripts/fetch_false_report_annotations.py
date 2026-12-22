#!/usr/bin/env python3
"""Fetch false-report annotations and render the audit-point Markdown report."""

import argparse
from datetime import date, datetime, time, timedelta, timezone
from getpass import getpass
from html.parser import HTMLParser
import json
import math
import os
from pathlib import Path
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

PROXY_ORIGIN = "https://az-mlr-tool-box.nullht.com"
APP_ORIGIN = "https://ai-pre-review.astrazeneca.cn"
ENDPOINT = PROXY_ORIGIN + "/api/proxy/audit/annotation/list/page?" + urlencode(
    {"__base": APP_ORIGIN + "/web/api"}
)
REFERER = PROXY_ORIGIN + "/audit-findings"
TOKEN_ENV = "AZ_AUDIT_ANNOTATION_BEARER_TOKEN"
BEIJING = timezone(timedelta(hours=8))
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100
MAX_ROWS = 20000
MAX_PAGES = 1000
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
MAX_TOTAL_BYTES = 128 * 1024 * 1024
TIMEOUT_SECONDS = 25
TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9._~+/-]+=*$")
TASK_ID_PATTERN = re.compile(r"^(20\d{2})AZ(\d{2})(\d{2})(\d{5})$")
CONTENT_LABEL_PATTERN = re.compile(r"(?im)^\s*(tips|reason|text)\s*[:：]\s*")


class ToolError(ValueError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class PlainTextHTMLParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in {"br", "p", "div", "li", "tr"}:
            self.parts.append("\n")
        elif tag in {"td", "th"} and self.parts and not self.parts[-1].endswith((" ", "\n", "|")):
            self.parts.append(" | ")

    def handle_endtag(self, tag):
        if tag in {"p", "div", "li", "tr"}:
            self.parts.append("\n")

    def handle_data(self, data):
        self.parts.append(data)

    def text(self):
        value = "".join(self.parts).replace("\r\n", "\n").replace("\r", "\n")
        value = re.sub(r"[ \t]+\n", "\n", value)
        value = re.sub(r"\n{3,}", "\n\n", value)
        return value.strip()


def date_epoch_ms(value, *, end=False):
    try:
        parsed = datetime.strptime(value, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        raise ToolError(f"Invalid date {value!r}; expected YYYY-MM-DD.") from None
    boundary = datetime.combine(parsed, time.min, tzinfo=BEIJING)
    if end:
        boundary += timedelta(days=1, milliseconds=-1)
    return int(boundary.timestamp() * 1000)


def validate_token(token):
    if not isinstance(token, str):
        raise ToolError("Bearer token is required.")
    token = token.strip()
    if (not token or token.lower().startswith("bearer ") or
            len(token) > 8192 or not TOKEN_PATTERN.fullmatch(token)):
        raise ToolError("Use an authorized token value only, without the Bearer prefix.")
    return token


def get_token(environ=None, *, prompt=True):
    environ = os.environ if environ is None else environ
    token = environ.get(TOKEN_ENV, "")
    if token:
        return validate_token(token)
    if not prompt or not sys.stdin.isatty():
        raise ToolError(
            f"No token is configured. Set {TOKEN_ENV} locally or run from an interactive terminal."
        )
    try:
        return validate_token(getpass("Authorized Bearer token (input hidden; token only): "))
    except (EOFError, KeyboardInterrupt):
        raise ToolError("Token entry cancelled; no request was sent.") from None


def _read_page(raw, requested_page, requested_page_size):
    try:
        payload = json.loads(raw)
    except (ValueError, RecursionError):
        raise ToolError(f"Page {requested_page} was not valid JSON; stopped.") from None
    if not isinstance(payload, dict) or str(payload.get("code")) not in {"00000", "0", "200"}:
        raise ToolError(f"Page {requested_page} returned an unsuccessful application response; stopped.")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise ToolError(f"Page {requested_page} had an unrecognized response schema; stopped.")
    try:
        total = int(data["total"])
        page_num = int(data["page_num"])
        page_size = int(data["page_size"])
    except (KeyError, TypeError, ValueError):
        raise ToolError(f"Page {requested_page} omitted pagination metadata; stopped.") from None
    rows = data.get("rows")
    if (total < 0 or page_num != requested_page or page_size != requested_page_size
            or not isinstance(rows, list) or len(rows) > requested_page_size
            or any(not isinstance(row, dict) for row in rows)):
        raise ToolError(f"Page {requested_page} had invalid pagination data; stopped.")
    if any(row.get("finding_type") not in (None, "FALSE_REPORT") for row in rows):
        raise ToolError(f"Page {requested_page} contained a non-false-report row; stopped.")
    return str(payload["code"]), total, rows


def _request_page(page_num, page_size, start_ms, end_ms, token, opener):
    body = {
        "page_num": page_num,
        "page_size": page_size,
        "sorts": ["CREATED_TIME_DESC"],
        "finding_type": "FALSE_REPORT",
        "created_time_start": start_ms,
        "created_time_end": end_ms,
    }
    request = Request(
        ENDPOINT,
        data=json.dumps(body, separators=(",", ":")).encode("utf-8"),
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": "Bearer " + token,
            "Origin": PROXY_ORIGIN,
            "Referer": REFERER,
        },
        method="POST",
    )
    try:
        with opener.open(request, timeout=TIMEOUT_SECONDS) as response:
            status = getattr(response, "status", None)
            if status is None:
                status = response.getcode()
            if status != 200:
                raise ToolError(f"Unexpected HTTP status on page {page_num}; stopped.")
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except HTTPError as error:
        status = error.code
        error.close()
        raise ToolError(f"HTTP {status} on page {page_num}; stopped without retrying or following redirects.") from None
    except (URLError, OSError, TimeoutError):
        raise ToolError(f"Connection failed on page {page_num}; stopped without retrying.") from None
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ToolError(f"Page {page_num} exceeded the response size limit; stopped.")
    return _read_page(raw, page_num, page_size), len(raw)


def fetch_rows(start_date, end_date, token, *, page_size=DEFAULT_PAGE_SIZE, opener=None):
    if page_size < 1 or page_size > MAX_PAGE_SIZE:
        raise ToolError(f"page_size must be between 1 and {MAX_PAGE_SIZE}.")
    start_ms = date_epoch_ms(start_date)
    end_ms = date_epoch_ms(end_date, end=True)
    if start_ms > end_ms:
        raise ToolError("start-date must not be later than end-date.")
    token = validate_token(token)
    opener = opener if opener is not None else build_opener(NoRedirect())

    first_page, total_bytes = _request_page(1, page_size, start_ms, end_ms, token, opener)
    code, total, first_rows = first_page
    if total > MAX_ROWS:
        raise ToolError(f"Query returned {total} rows, above the safety limit {MAX_ROWS}; narrow the date range.")
    page_count = max(1, math.ceil(total / page_size))
    if page_count > MAX_PAGES:
        raise ToolError(f"Query needs more than {MAX_PAGES} pages; narrow the date range.")
    rows = list(first_rows)

    for page_num in range(2, page_count + 1):
        page, size = _request_page(page_num, page_size, start_ms, end_ms, token, opener)
        page_code, page_total, page_rows = page
        total_bytes += size
        if total_bytes > MAX_TOTAL_BYTES:
            raise ToolError("Combined API response exceeded the size limit; narrow the date range.")
        if page_total != total or page_code != code:
            raise ToolError("Pagination metadata changed during retrieval; stopped without producing a report.")
        rows.extend(page_rows)

    if len(rows) != total:
        raise ToolError(
            f"Retrieved {len(rows)} rows but the API reported total={total}; no report was written."
        )
    ids = [row.get("id") for row in rows if row.get("id") not in (None, "")]
    if len(ids) != len(set(ids)):
        raise ToolError("Duplicate record IDs appeared across pages; no report was written.")
    return {"code": code, "rows": rows, "total": total, "pages": page_count, "page_size": page_size}


def load_saved_response(path):
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        raise ToolError("Unable to read the saved API response as JSON.") from None
    if not isinstance(payload, dict) or str(payload.get("code")) not in {"00000", "0", "200"}:
        raise ToolError("Saved JSON is not a successful annotation API response.")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise ToolError("Saved JSON has an unrecognized annotation response schema.")
    try:
        total = int(data["total"])
        page_num = int(data["page_num"])
        page_size = int(data["page_size"])
        rows = data["rows"]
    except (KeyError, TypeError, ValueError):
        raise ToolError("Saved JSON omitted pagination metadata.") from None
    if (not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows)
            or page_num != 1 or page_size < 1 or total != len(rows)):
        raise ToolError("Saved JSON is partial or malformed; use a complete response or call the API.")
    if any(row.get("finding_type") not in (None, "FALSE_REPORT") for row in rows):
        raise ToolError("Saved JSON contains a non-false-report row.")
    return {"code": str(payload["code"]), "rows": rows, "total": total, "pages": 1, "page_size": page_size}


def task_date(task_id):
    match = TASK_ID_PATTERN.fullmatch(str(task_id or ""))
    if not match:
        return None, None
    year, month, day, sequence = map(int, match.groups())
    try:
        parsed = date(year, month, day)
    except ValueError:
        return None, None
    return parsed, sequence


def task_sort_key(task_id):
    parsed, sequence = task_date(task_id)
    if parsed is None:
        return (1, date.max, 2**63 - 1, str(task_id or ""))
    return (0, parsed, sequence, str(task_id))


def point_group(row):
    code = str(row.get("audit_point_code") or "")
    if "DECLARATION" in code.upper():
        return "声明类审核点"
    return str(row.get("audit_point_name") or "未命名审核点")


def _html_to_text(value):
    parser = PlainTextHTMLParser()
    try:
        parser.feed(str(value or ""))
        parser.close()
    except Exception:
        return str(value or "").strip()
    return parser.text()


def content_sections(value):
    text = _html_to_text(value)
    matches = list(CONTENT_LABEL_PATTERN.finditer(text))
    if not matches:
        return [("内容", text)] if text else []
    sections = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        body = text[match.end():end].strip()
        if body:
            sections.append((match.group(1).lower(), body))
    return sections


def timestamp_bjt(value):
    if value in (None, ""):
        return "-"
    try:
        if isinstance(value, (int, float)) or re.fullmatch(r"-?\d+(?:\.\d+)?", str(value)):
            moment = datetime.fromtimestamp(float(value) / 1000, tz=BEIJING)
        else:
            moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            moment = moment.replace(tzinfo=BEIJING) if moment.tzinfo is None else moment.astimezone(BEIJING)
    except (OverflowError, OSError, TypeError, ValueError):
        return str(value)
    return moment.strftime("%Y-%m-%d %H:%M:%S")


def md_cell(value):
    if value is None or value == "":
        return "-"
    text = str(value).replace("\r\n", "\n").replace("\r", "\n")
    return text.replace("|", "&#124;").replace("\n", "<br>")


def md_code(value):
    if value is None or value == "":
        return "-"
    return "`" + str(value).replace("`", "&#96;").replace("|", "&#124;") + "`"


def fenced_text(value):
    value = str(value or "")
    longest = max((len(match.group(0)) for match in re.finditer(r"`+", value)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}Plaintext\n{value}\n{fence}"


def _safe_log_address(value):
    value = str(value or "").strip()
    if not value:
        return "-"
    parsed = urlsplit(value)
    if parsed.scheme.lower() in {"http", "https"} and parsed.netloc:
        netloc = parsed.netloc.rsplit("@", 1)[-1]
        safe = urlunsplit((parsed.scheme, netloc, parsed.path, "", ""))
        if parsed.query or parsed.fragment:
            safe += "?<签名参数已隐藏>"
        return safe
    return value


def group_rows(rows):
    groups = {}
    for row in rows:
        groups.setdefault(point_group(row), []).append(row)
    return sorted(groups.items(), key=lambda item: -len(item[1]))


def _task_ids(rows):
    return sorted({str(row.get("task_id") or "-") for row in rows}, key=task_sort_key)


def _date_range(rows):
    dates = [task_date(row.get("task_id"))[0] for row in rows]
    dates = [value for value in dates if value is not None]
    if not dates:
        return "无法解析"
    return f"{min(dates).isoformat()} 至 {max(dates).isoformat()}"


def _report_date(start_date, end_date):
    return start_date if start_date == end_date else f"{start_date} 至 {end_date}"


def _finding_type(value):
    labels = {"FALSE_REPORT": "误报", "FALSE_NEGATIVE": "漏报"}
    return labels.get(str(value or ""), str(value or "-"))


def _basic_info_table(row):
    task_id = row.get("task_id")
    parsed, _ = task_date(task_id)
    values = [
        ("发现类型", _finding_type(row.get("finding_type"))),
        ("任务编号", md_code(task_id)),
        ("文件名称", md_cell(row.get("file_name"))),
        ("", ""),
        ("审计点名称", md_cell(row.get("audit_point_name"))),
        ("审计点编码", md_code(row.get("audit_point_code"))),
        ("注解类型", md_cell(row.get("annotation_type_name"))),
        ("详情 ID", md_code(row.get("id"))),
        ("审计任务 ID", md_code(row.get("audit_task_id"))),
        ("注解 ID", md_code(row.get("annotation_id"))),
        ("创建时间", timestamp_bjt(row.get("created_time"))),
        ("更新时间", timestamp_bjt(row.get("updated_time"))),
        ("创建人", md_cell(row.get("creator"))),
        ("更新人", md_cell(row.get("updater"))),
        ("任务日期（编号解析）", parsed.isoformat() if parsed else "无法解析"),
        ("审核结束时间", "当前接口未返回"),
    ]
    if len(values) % 2:
        values.append(("-", "-"))
    lines = ["|字段|内容|字段|内容|", "|---|---|---|---|"]
    for index in range(0, len(values), 2):
        a_name, a_value = values[index]
        b_name, b_value = values[index + 1]
        lines.append(f"|{a_name or '-'}|{a_value or '-'}|{b_name or '-'}|{b_value or '-'}|")
    return "\n".join(lines)


def _positions_section(row):
    positions = row.get("positions")
    positions = positions if isinstance(positions, list) else []
    lines = [f"**位置（{len(positions)} 项）**", ""]
    if not positions:
        lines.append("-")
        return "\n".join(lines)
    for index, position in enumerate(positions, 1):
        if not isinstance(position, dict):
            lines.append(f"- **位置 {index}**：{md_cell(position)}")
            continue
        page = position.get("page_number", position.get("page", "-"))
        bbox = json.dumps(position.get("bbox", "-"), ensure_ascii=False, separators=(",", ":"))
        detail = f"- **位置 {index}：P{md_cell(page)}**；bbox `{bbox}`"
        width = position.get("page_width")
        height = position.get("page_height")
        if width is not None and height is not None:
            detail += f"；页面尺寸 `{md_cell(width)} × {md_cell(height)}`"
        lines.append(detail)
        if position.get("match_text"):
            lines.append(f"  匹配文本：{fenced_text(position['match_text'])}")
    return "\n".join(lines)


def _annotation_detail(index, row):
    task_id = str(row.get("task_id") or "TaskID缺失")
    point_name = str(row.get("audit_point_name") or "未命名审核点")
    lines = [
        f"### {index}. {task_id}：{point_name}",
        "",
        "**基本信息**",
        "",
        _basic_info_table(row),
        "",
        "**注解内容**",
        "",
    ]
    sections = content_sections(row.get("content"))
    if not sections:
        lines.append("-")
    else:
        for label, body in sections:
            lines.extend([f"**{label}**", "", fenced_text(body), ""])
    if row.get("remark"):
        lines.extend(["**备注**", "", fenced_text(_html_to_text(row["remark"])), ""])
    lines.extend([_positions_section(row), ""])
    return "\n".join(lines)


def render_markdown(response, start_date, end_date, log_addresses=None):
    start_ms = date_epoch_ms(start_date)
    end_ms = date_epoch_ms(end_date, end=True)
    if start_ms > end_ms:
        raise ToolError("start-date must not be later than end-date.")
    rows = response["rows"]
    log_addresses = log_addresses or {}
    groups = group_rows(rows)
    distinct_tasks = {str(row.get("task_id") or "-") for row in rows}
    position_count = sum(
        len(row.get("positions")) for row in rows if isinstance(row.get("positions"), list)
    )
    group_names = {name for name, _ in groups}
    unknown_log_keys = set(log_addresses) - group_names
    if unknown_log_keys:
        raise ToolError("Log-address map contains group names that do not exist in the API result.")

    lines = [
        "# 误报注解按审核点汇总",
        "",
        f"**数据日期：** {_report_date(start_date, end_date)}（北京时间）",
        "",
        f"本报告整理接口返回的 **{len(rows)} 条误报注解**，涉及 **{len(distinct_tasks)} 个任务编号**、**{len(groups)} 个分组**和 **{position_count} 个位置框**。本报告仅整理记录，不独立判断误报是否成立。",
        "",
        "## 数据范围与解析说明",
        "",
        f"- 响应校验：`code={response['code']}`，`total={response['total']}`，读取 `{response['pages']}` 页、`page_size={response['page_size']}`；返回条数与 total 一致。",
        "",
        f"- 查询条件：发现类型为 `FALSE_REPORT`，创建时间范围为 {_report_date(start_date, end_date)}（北京时间），按创建时间倒序请求。",
        "",
        "- 分组规则：`audit_point_code` 含 `DECLARATION` 的记录统一归入“声明类审核点”；其他记录按 `audit_point_name` 分组。",
        "",
        "- 排序规则：分组按注解条数降序；数量相同时保留接口中的首次出现顺序。组内任务号按解析日期正序，再按末尾 5 位数值升序；末尾数字仅作序列排序键，不解释为时刻。",
        "",
        "- 任务结束时间：当前列表接口没有结束时间、完成时间或同义时间字段。`created_time` / `updated_time` 是注解记录的创建和更新时间，不能代替审核任务结束时间。",
        "",
        "- 任务号样本符合 `YYYYAZMMDDNNNNN` 形态。例如 `2026AZ113011576` 解析为 `2026-11-30`；末尾 `11576` 按序列号排序，不解释为时间。该格式含义基于样本，不替代平台正式编号规范。",
        "",
        "- `bbox`、页码、页面尺寸和匹配文本按接口原值保留，未换算坐标；HTML 内容转换为可读纯文本，保留表格单元格顺序，不保留样式标签。",
        "",
        "## 分组概览",
        "",
        "|排序|审核点分组|注解条数|任务编号（按任务日期正序）|任务日期范围（任务号解析）|综合日志地址|",
        "|---:|---|---:|---|---|---|",
    ]
    for order, (name, group) in enumerate(groups, 1):
        task_cell = "<br>".join(md_code(task_id) for task_id in _task_ids(group)) or "-"
        address = _safe_log_address(log_addresses.get(name))
        address_cell = md_code(address) if address != "-" else "-"
        lines.append(
            f"|{order}|{md_cell(name)}|{len(group)}|{task_cell}|{_date_range(group)}|{address_cell}|"
        )

    if not groups:
        lines.append("|-|无记录|0|-|无法解析|-|")

    for group_name, group in groups:
        lines.extend(["", f"## {group_name}（{len(group)} 条）", ""])
        ordered = sorted(group, key=lambda row: task_sort_key(row.get("task_id")))
        for index, row in enumerate(ordered, 1):
            lines.append(_annotation_detail(index, row))
    return "\n".join(lines).rstrip() + "\n"


def _load_log_addresses(path):
    if path is None:
        return {}
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        raise ToolError("Unable to read --log-addresses as JSON.") from None
    if not isinstance(value, dict) or any(
            not isinstance(key, str) or not isinstance(address, str)
            for key, address in value.items()):
        raise ToolError("--log-addresses must be a JSON object mapping group names to strings.")
    return value


def _write_report(output, text):
    path = Path(output)
    if path.exists():
        raise ToolError("Output already exists; choose a new path to avoid overwriting evidence.")
    if not path.parent.is_dir():
        raise ToolError("Output directory does not exist; create or choose an existing directory.")
    try:
        with path.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
    except OSError:
        raise ToolError("Unable to create the Markdown report.") from None
    return path.resolve()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start-date", required=True, help="Inclusive Beijing date, YYYY-MM-DD.")
    parser.add_argument("--end-date", required=True, help="Inclusive Beijing date, YYYY-MM-DD.")
    parser.add_argument("--page-size", type=int, default=DEFAULT_PAGE_SIZE)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--log-addresses", type=Path,
                        help="Optional JSON mapping displayed group names to supplied log paths/URLs.")
    parser.add_argument("--input-json", type=Path,
                        help="Render a complete saved API response without network access.")
    parser.add_argument("--allow-network", action="store_true",
                        help="Required for live API requests; no request is sent without this flag.")
    parser.add_argument("--no-prompt-token", action="store_true",
                        help="Fail instead of prompting when the local token environment variable is absent.")
    args = parser.parse_args(argv)

    try:
        if args.output.exists():
            raise ToolError("Output already exists; choose a new path to avoid overwriting evidence.")
        if not args.output.parent.is_dir():
            raise ToolError("Output directory does not exist; create or choose an existing directory.")
        if args.input_json:
            if args.allow_network:
                raise ToolError("--input-json and --allow-network cannot be used together.")
            response = load_saved_response(args.input_json)
        else:
            if not args.allow_network:
                raise ToolError("No API request sent. Live mode requires --allow-network.")
            token = get_token(prompt=not args.no_prompt_token)
            response = fetch_rows(args.start_date, args.end_date, token, page_size=args.page_size)
        log_addresses = _load_log_addresses(args.log_addresses)
        report = render_markdown(response, args.start_date, args.end_date, log_addresses)
        output = _write_report(args.output, report)
    except ToolError as error:
        parser.exit(2, f"{error}\n")

    print(json.dumps({
        "output": str(output),
        "annotations": response["total"],
        "tasks": len({str(row.get("task_id") or "-") for row in response["rows"]}),
        "groups": len(group_rows(response["rows"])),
        "pages": response["pages"],
        "page_size": response["page_size"],
    }, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
