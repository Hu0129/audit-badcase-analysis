#!/usr/bin/env python3
"""Create or verify/reuse a task package, without contacting external services."""

import argparse
import gzip
import hashlib
import json
import sys
import uuid
from pathlib import Path

from analyze_logs import sources
from evidence_manifest import file_sha256, load_integrity
from extract_task_scope import collect


def parser_fingerprint():
    root = Path(__file__).resolve().parent
    return {name: file_sha256(root / name) for name in
            ("prepare_task_package.py", "extract_task_scope.py", "analyze_logs.py",
             "log_headers.py", "evidence_manifest.py")}


def source_stats(paths):
    return [{"path": str(path), "bytes": path.stat().st_size,
             "mtime_ns": path.stat().st_mtime_ns} for path in paths]


def source_hashes(paths):
    result = {}
    for path in paths:
        opener = gzip.open if path.suffix.lower() == ".gz" else open
        digest = hashlib.sha256()
        with opener(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        result[str(path)] = digest.hexdigest()
    return result


def prepare(inputs, task, cache_root, encoding="utf-8-sig", force=False, progress=False):
    paths = sources(inputs)
    identity = {"task": task, "sources": source_stats(paths), "encoding": encoding,
                "parser_sha256": parser_fingerprint()}
    key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode("utf-8")).hexdigest()
    root = Path(cache_root).resolve()
    candidates = sorted(root.glob(key + "-*/reuse.json")) if root.exists() and not force else []
    digests = source_hashes(paths) if candidates else None
    if source_stats(paths) != identity["sources"]:
        raise ValueError("Source changed during reuse validation; use stable local copies.")
    rejected = 0
    for manifest_path in candidates:
        directory = manifest_path.parent
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if manifest["identity"] != identity:
                raise ValueError("Package identity changed.")
            if manifest["summary_sha256"] != file_sha256(directory / "summary.json"):
                raise ValueError("Package summary changed.")
            summary = json.loads((directory / "summary.json").read_text(encoding="utf-8"))
            expected = {item["path"]: item["content_sha256"] for item in summary["inputs"]}
            if expected != digests:
                raise ValueError("Source contents changed.")
            for name in ("task.ndjson", "task.log", "unresolved.ndjson", "point-unassigned.ndjson"):
                if summary["artifact_sha256"][name] != file_sha256(directory / name):
                    raise ValueError("Package artifact changed.")
            integrity = load_integrity(directory / "task.ndjson", task)
            if source_stats(paths) != identity["sources"]:
                raise ValueError("Source changed during reuse validation.")
        except (OSError, ValueError, KeyError, TypeError):
            rejected += 1
            continue
        return {"mode": "reused", "task": task, "output": str(directory),
                "task_index": str(directory / "task.ndjson"), "package": integrity,
                "source_validation": "full_content_sha256", "rejected_candidates": rejected}
    directory = root / (key + "-" + uuid.uuid4().hex[:12])
    summary = collect(paths, task, directory, encoding, progress)
    collected_stats = [{k: item[k] for k in ("path", "bytes", "mtime_ns")} for item in summary["inputs"]]
    if collected_stats != identity["sources"] or source_stats(paths) != identity["sources"]:
        raise ValueError("Source changed before collection; package is not registered for reuse.")
    manifest = {"identity": identity, "summary_sha256": file_sha256(directory / "summary.json")}
    with (directory / "reuse.json").open("x", encoding="utf-8") as handle:
        json.dump(manifest, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    return {"mode": "collected", "task": task, "output": str(directory),
            "task_index": str(directory / "task.ndjson"), "package": summary["integrity"],
            "source_validation": "two_pass_content_sha256", "rejected_candidates": rejected}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", nargs="+")
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--cache-root", type=Path, required=True)
    parser.add_argument("--encoding", default="utf-8-sig")
    parser.add_argument("--force", action="store_true", help="Create a new package without overwriting old evidence.")
    parser.add_argument("--progress", action="store_true")
    args = parser.parse_args()
    try:
        result = prepare(args.inputs, args.task_id, args.cache_root, args.encoding, args.force, args.progress)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, LookupError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
