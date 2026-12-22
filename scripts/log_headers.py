"""Shared parsing of audit log headers, independent of log body contents."""

import re

PREFIX = re.compile(r"^line\s+(\d+)\s*:\s?(.*)$")
HEADER = re.compile(
    r"^(?P<time>\d{4}-\d\d-\d\d \d\d:\d\d:\d\d[.,]\d{3})\s+"
    r"(?:\[(?P<service>[^\]]+)\]\s+)?(?P<level>TRACE|DEBUG|INFO|WARN|ERROR)\s+"
    r"\[(?P<context>[^\]]*)\]\s+\[(?P<thread>[^\]]*)\]\s*(?P<message>.*)$"
)
START = re.compile(
    rb"^(?:\xef\xbb\xbf)?(?:line\s+\d+\s*:\s*)?\d{4}-\d\d-\d\d \d\d:\d\d:\d\d[.,]\d{3}\s"
)
TAGS = re.compile(
    r"(?:^|,\s*)(TaskID|Point):\s*(.*?)(?=,\s*[A-Za-z][A-Za-z0-9_ -]*:|$)"
)


def strip_prefix(line):
    line = line.lstrip("\ufeff")
    match = PREFIX.match(line)
    return (match.group(2), int(match.group(1))) if match else (line, None)


def context_tags(context):
    values = dict(TAGS.findall(context))
    task, point = values.get("TaskID"), values.get("Point")
    return {
        "task": task.split("->", 1)[0].strip() if task else None,
        "point": point.split("->", 1)[0].strip() if point else None,
        "task_context": task,
        "point_context": point,
    }


def header_fields(line):
    content, _ = strip_prefix(line)
    match = HEADER.match(content)
    if not match:
        return {}
    fields = match.groupdict()
    fields["service"] = fields.get("service") or ""
    return fields
