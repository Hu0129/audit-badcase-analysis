#!/usr/bin/env python3
"""Build a bounded task log package, including multiline records and ID-linked AI calls."""

import argparse
import bisect
import collections
import datetime
import gzip
import hashlib
import json
import re
import sys
from pathlib import Path

from analyze_logs import json_at_lines, scrub
from evidence_manifest import SCHEMA_VERSION, file_sha256, summarize_integrity
from log_headers import START, context_tags, header_fields, strip_prefix

MAX_LINE = 8 * 1024 * 1024
MAX_RECORD = 8 * 1024 * 1024
TASK_BUDGET = 32 * 1024 * 1024
CANDIDATE_BUDGET = 8 * 1024 * 1024
MAX_KEYS = 20000
CALL_LINE = re.compile(
    rb"(?mi)^\s*(?:request[ _-]?id|call[ _-]?id)\s*[:=]\s*[\"']?([A-Za-z0-9_-]{8,128})\b"
)
ERROR_CALL = re.compile(rb"(?:completable futures request error|retry request)\s*:\s*([A-Za-z0-9_-]{8,128})\b", re.I)
PROMPT_START = re.compile(rb"(?mi)^\s*(?:system message|user message|assistant message)\s*:")
AI_MARKERS = (b"GPT START", b"GPT END", b"chat completions", b"chat/completions", b"completable futures", b"OpenAI")


def records(path, counts, encoding="utf-8-sig", progress=False, digest=None):
    """Frame complete records before filtering; never attach a new timestamped record implicitly."""
    opener = gzip.open if path.suffix.lower() == ".gz" else open
    compressed = path.suffix.lower() == ".gz"
    parts, size, invalid = [], 0, False
    first, last, position = 1, 0, 0
    with opener(path, "rb") as handle:
        while True:
            offset = handle.tell()
            raw = handle.readline(MAX_LINE + 1)
            if not raw:
                break
            if digest is not None:
                digest.update(raw)
            counts["physical_lines"] += 1
            number = counts["physical_lines"]
            if START.match(raw):
                if parts and not invalid:
                    yield {"raw": b"".join(parts), "physical_line": first, "end_line": last,
                           "byte_offset": None if compressed else position}
                elif invalid:
                    counts["incomplete_records_omitted"] += 1
                parts, size, invalid = [], 0, False
                first, position = number, offset
            if len(raw) > MAX_LINE:
                invalid = True
                counts["oversized_lines_omitted"] += 1
                while not raw.endswith(b"\n"):
                    raw = handle.readline(MAX_LINE + 1)
                    if not raw:
                        break
                    if digest is not None:
                        digest.update(raw)
            if not invalid:
                size += len(raw)
                if size > MAX_RECORD:
                    invalid, parts = True, []
                else:
                    parts.append(raw)
            last = number
            if progress and number % 1000000 == 0:
                print(f"Scanned {number:,} physical lines", file=sys.stderr, flush=True)
        if parts and not invalid:
            yield {"raw": b"".join(parts), "physical_line": first, "end_line": last,
                   "byte_offset": None if compressed else position}
        elif invalid:
            counts["incomplete_records_omitted"] += 1


def metadata(record, encoding="utf-8-sig"):
    first = record["raw"].split(b"\n", 1)[0].decode(encoding).rstrip("\r")
    _, hint = strip_prefix(first)
    fields = header_fields(first)
    context = fields.pop("context", "")
    fields.update(context_tags(context), export_line_hint=hint)
    task = fields.get("task")
    fields["ownership"] = "explicit_header_task" if task else None
    # A task ID inside a prompt is not envelope ownership. Only inspect HTTP envelopes.
    raw = record["raw"]
    if not task and b"GPT START" not in raw and any(x in raw for x in (b">>> START REQUEST <<<", b">>> RESPONSE <<<")):
        text = raw.decode(encoding)
        for obj in json_at_lines(text):
            if not isinstance(obj, dict):
                continue
            payload = obj.get("data", obj)
            if not isinstance(payload, dict) or not isinstance(payload.get("task_id"), str):
                continue
            ap = payload.get("auditPoint") or {}
            fields.update(task=payload["task_id"].split("->", 1)[0],
                          point=ap.get("name") if isinstance(ap, dict) else None,
                          ownership="http_payload_task", envelope_request_id=payload.get("request_id"))
            break
    return fields


def call_ids(record, fields=None):
    raw = record["raw"]
    prompt = PROMPT_START.search(raw)
    envelope = raw[:prompt.start()] if prompt else raw
    keys = {m.group(1).decode("ascii") for m in CALL_LINE.finditer(envelope)}
    keys.update(m.group(1).decode("ascii") for m in ERROR_CALL.finditer(raw.split(b"\n", 1)[0]))
    request = (fields or {}).get("envelope_request_id")
    if isinstance(request, str) and re.fullmatch(r"[A-Za-z0-9_-]{8,128}", request):
        keys.add(request)
    return keys


def seconds(value):
    return datetime.datetime.fromisoformat(value.replace(",", ".")).timestamp() if value else None


class Pool:
    def __init__(self, budget):
        self.budget, self.used, self.items, self.omitted = budget, 0, [], 0

    def add(self, item):
        size = len(json.dumps(item, ensure_ascii=False).encode("utf8")) + 1
        if self.used + size > self.budget:
            self.omitted += 1
            return False
        self.used += size
        self.items.append(item)
        return True


def item_for(source, record, fields, task=None, **extra):
    return {"file": str(source), "physical_line": record["physical_line"], "end_line": record["end_line"],
            "byte_offset": record["byte_offset"], **fields, "task": task or fields.get("task"),
            "message": scrub(str(fields.get("message", "")))[:240],
            "text": scrub(record["raw"].decode(extra.pop("encoding", "utf-8-sig")).rstrip("\r\n")),
            "source_record_sha256": hashlib.sha256(record["raw"]).hexdigest(), **extra}


def walk_records(paths, counts, encoding, progress, fingerprints):
    for source in paths:
        local = collections.Counter()
        digest = hashlib.sha256()
        for record in records(source, local, encoding, progress, digest):
            record["file"] = str(source)
            yield record
        counts.update(local)
        fingerprints[str(source)] = digest.hexdigest()


def collect(source, task, output, encoding="utf-8-sig", progress=False):
    paths = [source] if isinstance(source, (str, Path)) else list(source)
    paths = sorted({Path(path).resolve() for path in paths})
    if not paths or any(not path.is_file() for path in paths):
        raise ValueError("Provide one or more existing log files.")
    output = Path(output).resolve()
    if not task or not task.isascii():
        raise ValueError("Provide an ASCII task ID.")
    if output.exists():
        raise ValueError("Use a new output directory; existing evidence is never overwritten.")
    before = {path: path.stat() for path in paths}
    direct, pending, candidates = Pool(TASK_BUDGET), Pool(CANDIDATE_BUDGET), Pool(CANDIDATE_BUDGET)
    owners = {}
    task_times, threads = [], set()
    counts = collections.Counter()
    first_hashes, second_hashes = {}, {}
    target_bytes = task.encode("ascii")
    if progress:
        print("Pass 1/2: collect task records and their call IDs", file=sys.stderr, flush=True)
    for record in walk_records(paths, counts, encoding, progress, first_hashes):
        if target_bytes not in record["raw"]:
            continue
        fields = metadata(record, encoding)
        if fields.get("task") != task:
            counts["task_mentions_without_ownership"] += 1
            continue
        counts["explicit_task_records"] += 1
        direct.add(item_for(record["file"], record, fields, encoding=encoding))
        stamp = seconds(fields.get("time"))
        if stamp is not None:
            task_times.append(stamp)
        if fields.get("thread"):
            threads.add((fields.get("service"), fields["thread"]))
        for key in call_ids(record, fields):
            if key not in owners and len(owners) >= MAX_KEYS:
                counts["call_keys_omitted"] += 1
                continue
            owner = owners.setdefault(key, {"points": set(), "locations": [], "times": []})
            if fields.get("point"):
                owner["points"].add(fields["point"])
            elif fields.get("service"):
                owner["points"].add(fields["service"])
            if len(owner["locations"]) < 8:
                owner["locations"].append((record["file"], record["physical_line"]))
            if stamp is not None:
                owner["times"].append(stamp)
    task_times.sort()
    foreign_keys = set()
    pass2 = collections.Counter()
    if progress:
        print("Pass 2/2: join untagged records by call ID; isolate uncertain candidates", file=sys.stderr, flush=True)
    for record in walk_records(paths, pass2, encoding, progress, second_hashes):
        http = b"GPT START" not in record["raw"] and any(x in record["raw"] for x in (b">>> START REQUEST <<<", b">>> RESPONSE <<<"))
        fields = metadata(record, encoding) if http else None
        keys = call_ids(record, fields)
        matched = keys.intersection(owners)
        ai = any(marker in record["raw"] for marker in AI_MARKERS)
        # Most unrelated records need no decoding in the second streaming pass.
        if not matched and not ai:
            continue
        fields = fields or metadata(record, encoding)
        if fields.get("task"):
            if fields["task"] != task:
                foreign_keys.update(matched)
            continue
        if matched:
            pending.add(item_for(record["file"], record, fields, encoding=encoding, matched_call_ids=sorted(matched)))
            continue
        stamp = seconds(fields.get("time"))
        if stamp is None or not task_times:
            continue
        i = bisect.bisect_left(task_times, stamp)
        near = any(abs(task_times[j] - stamp) <= 5 for j in (i-1, i) if 0 <= j < len(task_times))
        if near:
            candidates.add(item_for(record["file"], record, fields, encoding=encoding, ownership="unresolved_candidate",
                                    candidate_reason="AI log near target activity; task ownership is unconfirmed",
                                    same_thread_hint=(fields.get("service"), fields.get("thread")) in threads))
    for item in pending.items:
        usable = [key for key in item["matched_call_ids"] if key not in foreign_keys]
        stamp = seconds(item.get("time"))
        # IDs may be printed before the tagged completion/error; forward joins are supported.
        usable = [key for key in usable if stamp is None or not owners[key]["times"]
                  or min(abs(stamp-t) for t in owners[key]["times"]) <= 300]
        points = set().union(*(owners[key]["points"] for key in usable)) if usable else set()
        conflict = item.get("point") and points and item["point"] not in points
        if usable and not conflict:
            locations = sorted({loc for key in usable for loc in owners[key]["locations"]})
            item.update(task=task, point=next(iter(points)) if len(points)==1 else item.get("point"),
                        possible_points=sorted(points), ownership="correlated_call_id",
                         ownership_evidence_lines=sorted({line for _, line in locations}),
                         ownership_evidence_locations=[{"file": file, "physical_line": line}
                                                       for file, line in locations])
            direct.add(item)
            counts["correlated_task_records"] += 1
        else:
            item.update(ownership="unresolved_candidate", candidate_reason="Call ID collision, point conflict, or outside 300-second association window")
            candidates.add(item)
    if first_hashes != second_hashes:
        raise ValueError("Source contents changed between collection passes; no package was written.")
    for path in paths:
        after = path.stat()
        old = before[path]
        if (old.st_size, old.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ValueError("Source changed during collection; no evidence package was written.")
    output.mkdir(parents=True)
    order = lambda x: ((x.get("time") or "").replace(",", "."), x["file"], x["physical_line"])
    direct.items.sort(key=order)
    candidates.items.sort(key=order)
    for name, items in [("task.ndjson", direct.items), ("unresolved.ndjson", candidates.items),
                        ("point-unassigned.ndjson", [x for x in direct.items if not x.get("point")])]:
        with (output/name).open("x", encoding="utf8") as handle:
            for item in items:
                handle.write(json.dumps(item, ensure_ascii=False)+"\n")
    with (output/"task.log").open("x", encoding="utf8") as handle:
        for item in direct.items:
            handle.write(item["text"]+"\n")
    summary = {"schema_version": SCHEMA_VERSION,
               "input": str(paths[0]) if len(paths) == 1 else None,
               "inputs": [{"path": str(path), "bytes": before[path].st_size,
                           "mtime_ns": before[path].st_mtime_ns,
                           "content_sha256": first_hashes[str(path)],
                           "hash_scope": "decompressed_bytes" if path.suffix.lower() == ".gz" else "raw_bytes"}
                          for path in paths],
               "bytes": sum(info.st_size for info in before.values()),
               "mtime_ns": before[paths[0]].st_mtime_ns if len(paths) == 1 else None,
               "task": task, "counts": dict(counts), "pass2_counts": dict(pass2),
               "task_records_written": len(direct.items), "unresolved_records_written": len(candidates.items),
               "point_unassigned_records": sum(not (x.get("point") or x.get("service")) for x in direct.items),
               "point_distribution": dict(collections.Counter(x.get("point") or x.get("service") or "unassigned" for x in direct.items)),
               "call_id_conflicts": len(foreign_keys), "call_keys": len(owners),
               "task_output_omitted": direct.omitted, "pending_output_omitted": pending.omitted,
               "candidate_output_omitted": candidates.omitted, "output": str(output),
               "limits": {"record_bytes": MAX_RECORD, "task_json_bytes": TASK_BUDGET,
                          "candidate_json_bytes": CANDIDATE_BUDGET, "join_seconds": 300, "candidate_seconds": 5},
               "scope": "Two passes across all supplied files share call IDs and conflicts. Multiline framing is per file; records split mid-body across rotation are not automatically reconstructed. Untagged records require call-ID evidence; nearby AI records remain unresolved."}
    summary["artifact_sha256"] = {name: file_sha256(output / name) for name in
                                  ("task.ndjson", "task.log", "unresolved.ndjson", "point-unassigned.ndjson")}
    summary["integrity"] = summarize_integrity(summary, verified=True)
    (output/"summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2)+"\n", encoding="utf8")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", nargs="+")
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--output", type=Path, required=True, help="New directory for the task package.")
    parser.add_argument("--encoding", default="utf-8-sig")
    parser.add_argument("--progress", action="store_true")
    args = parser.parse_args()
    try:
        print(json.dumps(collect(args.input, args.task_id, args.output, args.encoding, args.progress), ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, UnicodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
