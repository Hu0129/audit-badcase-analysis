#!/usr/bin/env python3
"""Bounded, streaming anchor search for raw or line-numbered audit-log exports."""

import argparse
import collections
import datetime
import gzip
import hashlib
import json
import re
import sys
from pathlib import Path

from analyze_logs import scrub
from evidence_manifest import (MAX_INDEX_LINE, load_integrity, refine_integrity,
                               save_index_metadata, sidecar_path, summarize_integrity)
from log_headers import context_tags, header_fields, strip_prefix

MAX_LINE = 8 * 1024 * 1024
MAX_EVIDENCE = 16 * 1024 * 1024


def write_evidence(writer, item, counts):
    if not writer:
        return
    line = json.dumps(item, ensure_ascii=False) + "\n"
    size = len(line.encode("utf-8"))
    if counts["evidence_output_bytes"] + size > MAX_EVIDENCE:
        counts["evidence_output_records_omitted"] += 1
        return
    writer.write(line)
    counts["evidence_output_bytes"] += size
    counts["evidence_records_written"] += 1


def preview_item(item, excerpt):
    preview = dict(item)
    preview["message"] = scrub(str(preview.get("message", "")))[:excerpt]
    preview["text_truncated_for_display"] = len(preview["text"]) > excerpt
    preview["text"] = preview["text"][:excerpt]
    return preview


def accepts(content, fields, task, point, contains, any_terms, compiled, since, until, thread):
    if task and fields.get("task") != task:
        return False
    if point and point not in (fields.get("point"), fields.get("service")):
        return False
    timestamp = fields.get("time")
    if (since or until) and not timestamp:
        return False
    timestamp = timestamp.replace(",", ".") if timestamp else None
    return not (
        (since and timestamp < since) or (until and timestamp > until)
        or (thread and fields.get("thread") != thread)
        or not all(term in content for term in contains)
        or (any_terms and not any(term in content for term in any_terms))
        or (compiled and not compiled.search(content))
    )


def search_index(path, task, point=None, contains=(), any_terms=(), pattern=None,
                 since=None, until=None, thread=None, limit=20, excerpt=1200, output=None):
    """Filter a previous small NDJSON index while preserving original source locations."""
    path = Path(path).resolve()
    before = path.stat()
    package = load_integrity(path, task)
    filters = {"point": point, "contains_all": list(contains), "contains_any": list(any_terms),
               "regex": pattern, "since": since, "until": until, "thread": thread}
    compiled = re.compile(pattern) if pattern else None
    counts = collections.Counter()
    previews = []
    writer = None
    try:
        if output:
            if sidecar_path(output).exists():
                raise FileExistsError("Output metadata already exists; choose a new evidence path.")
            Path(output).parent.mkdir(parents=True, exist_ok=True)
            writer = Path(output).open("x", encoding="utf-8")
        with path.open("rb") as handle:
            while True:
                raw = handle.readline(MAX_INDEX_LINE + 1)
                if not raw:
                    break
                if len(raw) > MAX_INDEX_LINE:
                    raise ValueError("Oversized index record; split a local input copy before collection.")
                counts["index_records"] += 1
                item = json.loads(raw)
                if not isinstance(item, dict) or not all(k in item for k in ("file", "physical_line", "text")):
                    raise ValueError("Not an evidence index produced by this tool.")
                if (since or until) and not item.get("time") and accepts(
                        item["text"], item, task, point, contains, any_terms, compiled, None, None, thread):
                    counts["untimed_payloads_excluded"] += 1
                if not accepts(item["text"], item, task, point, contains, any_terms,
                               compiled, since, until, thread):
                    continue
                item["text"] = scrub(item["text"])
                item["message"] = scrub(str(item.get("message", "")))
                counts["matched_records"] += 1
                write_evidence(writer, item, counts)
                if len(previews) < limit:
                    previews.append(preview_item(item, excerpt))
        after = path.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ValueError("Evidence index changed during search; disregard the output.")
        package = refine_integrity(package, counts, filters)
        if writer:
            writer.close()
            save_index_metadata(output, task, package, path)
        return {"input": str(path), "mode": "filter_existing_evidence_index",
                "counts": dict(counts), "matches": previews, "package": package,
                "full_matches_file": str(Path(output).resolve()) if output else None,
                "scope": "Only records in this index are searched; absence here is not absence from the source log."}
    finally:
        if writer:
            writer.close()


def decode_line(raw, encoding="utf-8-sig"):
    text = raw.decode(encoding).rstrip("\r\n")
    content, original_line = strip_prefix(text)
    fields = header_fields(content)
    if fields:
        fields.update(context_tags(fields.pop("context", "")))
    elif content.lstrip().startswith("{"):
        try:
            obj = json.loads(content)
            payload = obj.get("data", obj)
            if isinstance(payload, dict) and payload.get("task_id"):
                fields = {"task": payload["task_id"].split("->", 1)[0],
                          "point": (payload.get("auditPoint") or {}).get("name"),
                          "time": None, "thread": None, "service": None, "level": None,
                          "message": "HTTP JSON payload; time/ownership must be cross-checked"}
        except (ValueError, AttributeError, RecursionError):
            pass
    return content, original_line, fields


def search(path, task=None, point=None, contains=(), any_terms=(), pattern=None,
           since=None, until=None, thread=None, limit=20, excerpt=1200,
           output=None, encoding="utf-8-sig", with_hash=False):
    path = Path(path).resolve()
    before = path.stat()
    digest = hashlib.sha256() if with_hash else None
    counts = collections.Counter()
    points = collections.Counter()
    previews, seen = [], set()
    compiled = re.compile(pattern) if pattern else None
    if output:
        if sidecar_path(output).exists():
            raise FileExistsError("Output metadata already exists; choose a new evidence path.")
        Path(output).parent.mkdir(parents=True, exist_ok=True)
    writer = Path(output).open("x", encoding="utf-8") if output else None
    opener = gzip.open if path.suffix.lower() == ".gz" else open
    task_bytes = task.encode("ascii") if task else None
    try:
        with opener(path, "rb") as handle:
            offset, number = 0, 0
            while True:
                raw = handle.readline(MAX_LINE + 1)
                if not raw:
                    break
                number += 1
                start = offset
                offset += len(raw)
                counts["physical_lines"] += 1
                if digest:
                    digest.update(raw)
                if len(raw) > MAX_LINE:
                    counts["oversized_lines_skipped"] += 1
                    while not raw.endswith(b"\n"):
                        raw = handle.readline(MAX_LINE + 1)
                        if not raw:
                            break
                        offset += len(raw)
                        if digest:
                            digest.update(raw)
                    continue
                # Reject unrelated tasks before decoding or parsing their contents.
                if task_bytes and task_bytes not in raw:
                    continue
                content, original, fields = decode_line(raw, encoding)
                if not fields:
                    if task and task in content:
                        counts["unattributed_task_mentions"] += 1
                    continue
                if task and fields["task"] != task:
                    continue
                counts["task_anchors"] += 1
                label = fields.get("point") or fields.get("service") or "unknown"
                points[label] += 1
                if point and point not in (fields.get("point"), fields.get("service")):
                    continue
                timestamp = fields.get("time")
                if (since or until) and not timestamp:
                    counts["untimed_payloads_excluded"] += 1
                    continue
                if since and timestamp.replace(",", ".") < since:
                    continue
                if until and timestamp.replace(",", ".") > until:
                    continue
                if thread and fields.get("thread") != thread:
                    continue
                counts["point_anchors"] += 1
                if not all(term in content for term in contains):
                    continue
                if any_terms and not any(term in content for term in any_terms):
                    continue
                if compiled and not compiled.search(content):
                    continue
                counts["matched_before_dedup"] += 1
                fingerprint = hashlib.sha256(content.encode("utf-8")).digest()
                if fingerprint in seen:
                    counts["exact_duplicate_matches"] += 1
                    continue
                if len(seen) < 100000:
                    seen.add(fingerprint)
                else:
                    counts["dedup_capacity_exceeded"] += 1
                counts["unique_matches"] += 1
                if original and content.endswith("..."):
                    counts["possibly_truncated_export_matches"] += 1
                fields["message"] = scrub(str(fields.get("message", "")))
                item = {"file": str(path), "physical_line": number, "export_line_hint": original,
                        "byte_offset": None if path.suffix.lower() == ".gz" else start,
                        **fields, "text": scrub(content)}
                write_evidence(writer, item, counts)
                if len(previews) < limit:
                    previews.append(preview_item(item, excerpt))
        after = path.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ValueError("Input changed during search; disregard the output and rerun against a stable copy.")
        filters = {"point": point, "contains_all": list(contains), "contains_any": list(any_terms),
                   "regex": pattern, "since": since, "until": until, "thread": thread,
                   "anchors_only": True}
        package = refine_integrity(summarize_integrity(), counts, filters)
        if writer:
            writer.close()
            save_index_metadata(output, task, package, path)
        return {"input": str(path), "bytes": before.st_size, "mtime_ns": before.st_mtime_ns,
                "sha256": digest.hexdigest() if digest else None, "counts": dict(counts),
                "package": package,
                "task_point_distribution": dict(points), "filters": {"task": task, "point": point,
                "contains_all": list(contains), "contains_any": list(any_terms), "regex": pattern,
                "since": since, "until": until, "thread": thread}, "matches": previews,
                "full_matches_file": str(Path(output).resolve()) if output else None,
                "scope": "Anchors only. Untagged/multiline context is not attributed automatically. Export line hints can repeat; cite physical lines or raw-file offsets. Evidence output is capped at 16 MiB; check omission counters."}
    finally:
        if writer:
            writer.close()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("input")
    p.add_argument("--task-id")
    p.add_argument("--point", help="Exact Point label or exact service name.")
    p.add_argument("--contains", action="append", default=[], help="Literal AND filter, repeatable.")
    p.add_argument("--any", action="append", default=[], dest="any_terms", help="Literal OR filter, repeatable.")
    p.add_argument("--regex")
    p.add_argument("--since")
    p.add_argument("--until")
    p.add_argument("--thread")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--excerpt", type=int, default=1200)
    p.add_argument("--output", type=Path, help="New NDJSON evidence file; full matching lines, not display excerpts.")
    p.add_argument("--sha256", action="store_true")
    p.add_argument("--encoding", default="utf-8-sig")
    p.add_argument("--from-index", action="store_true", help="Filter a saved NDJSON index without scanning the original large log again.")
    p.add_argument("--window-at-offset", type=int, help="Read context at a byte offset returned by a prior raw-file search.")
    p.add_argument("--window-line", type=int, help="Physical line at that offset, copied from the evidence index.")
    p.add_argument("--window-count", type=int, default=20)
    args = p.parse_args()
    try:
        if not 0 <= args.limit <= 200 or not 100 <= args.excerpt <= 4000:
            raise ValueError("Use limit 0..200 and excerpt 100..4000.")
        for name in ("since", "until"):
            value = getattr(args, name)
            if value:
                value = value.replace(",", ".")
                datetime.datetime.strptime(value, "%Y-%m-%d %H:%M:%S.%f")
                if not re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3}", value):
                    raise ValueError("Time windows require YYYY-MM-DD HH:MM:SS.mmm.")
                setattr(args, name, value)
        if args.since and args.until and args.since > args.until:
            raise ValueError("since must not be later than until.")
        if args.window_at_offset is not None:
            if args.from_index:
                raise ValueError("Context windows require the original raw file, not an index.")
            if args.window_at_offset < 0 or not args.window_line or args.window_line < 1 or not 1 <= args.window_count <= 80:
                raise ValueError("Window mode requires a nonnegative offset, a positive known physical line and count 1..80.")
            if args.input.lower().endswith(".gz"):
                raise ValueError("Byte-offset windows are available only for uncompressed inputs.")
            rows = []
            source = Path(args.input).resolve()
            before = source.stat()
            if args.window_at_offset >= before.st_size:
                raise ValueError("Offset is outside the input file.")
            with source.open("rb") as handle:
                if args.window_at_offset:
                    handle.seek(args.window_at_offset - 1)
                    if handle.read(1) != b"\n":
                        raise ValueError("Offset must be at the start of a physical line.")
                handle.seek(args.window_at_offset)
                for number in range(args.window_line, args.window_line + args.window_count):
                    position = handle.tell()
                    raw = handle.readline(MAX_LINE + 1)
                    if not raw:
                        break
                    if len(raw) > MAX_LINE:
                        raise ValueError("Window contains an oversized line; use a smaller pre-extracted input.")
                    text = scrub(raw.decode(args.encoding).rstrip("\r\n"))
                    rows.append({"file": str(source), "physical_line": number,
                                 "byte_offset": position, "text": text,
                                 "context_only": True})
            after = source.stat()
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise ValueError("Input changed during context read; disregard the output.")
            if args.output:
                args.output.parent.mkdir(parents=True, exist_ok=True)
                with args.output.open("x", encoding="utf-8") as writer:
                    for row in rows:
                        writer.write(json.dumps(row, ensure_ascii=False) + "\n")
            for row in rows:
                row["text_truncated_for_display"] = len(row["text"]) > args.excerpt
                row["text"] = row["text"][:args.excerpt]
            print(json.dumps({"input": str(Path(args.input).resolve()), "mode": "context_window_not_automatic_task_attribution",
                              "rows": rows}, ensure_ascii=False, indent=2))
            return 0
        if not args.task_id:
            raise ValueError("Provide --task-id to keep the search scoped to one task.")
        if args.from_index:
            result = search_index(args.input, args.task_id, args.point, args.contains, args.any_terms,
                                  args.regex, args.since, args.until, args.thread, args.limit,
                                  args.excerpt, args.output)
        else:
            result = search(args.input, args.task_id, args.point, args.contains, args.any_terms,
                            args.regex, args.since, args.until, args.thread, args.limit, args.excerpt,
                            args.output, args.encoding, args.sha256)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError, UnicodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
