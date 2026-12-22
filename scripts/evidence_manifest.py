"""Carry bounded evidence completeness and provenance through saved indexes."""

import copy
import hashlib
import json
from pathlib import Path

SCHEMA_VERSION = 2
MAX_INDEX_LINE = 32 * 1024 * 1024
GAP_KEYS = (
    "task_output_omitted", "pending_output_omitted", "candidate_output_omitted",
    "unresolved_records_written", "call_id_conflicts", "point_unassigned_records",
)


def file_sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sidecar_path(index):
    return Path(str(index) + ".meta.json")


def summarize_integrity(meta=None, verified=False):
    meta = meta or {}
    result = {key: meta.get(key, 0) for key in GAP_KEYS}
    for name in ("counts", "pass2_counts"):
        result[name] = {key: value for key, value in meta.get(name, {}).items()
                        if key.endswith("_omitted") or key == "task_mentions_without_ownership"}
    omissions = any(result[k] for k in GAP_KEYS if k.endswith("_omitted")) or any(
        value for name in ("counts", "pass2_counts") for key, value in result[name].items()
        if key.endswith("_omitted")
    )
    uncertain = any(result[k] for k in GAP_KEYS if not k.endswith("_omitted"))
    result["status"] = ("incomplete" if omissions else "unresolved" if uncertain
                        else "no_known_gaps" if verified else "unknown")
    result["metadata_verified"] = verified
    result["negative_conclusion_blocked"] = result["status"] != "no_known_gaps"
    result["limitation"] = "No known gaps is not proof of complete source logs or a business verdict."
    result["filters"] = []
    return result


def load_integrity(index, task):
    index = Path(index)
    sidecar = sidecar_path(index)
    if sidecar.exists():
        meta = json.loads(sidecar.read_text(encoding="utf-8"))
        if meta.get("task") != task or meta.get("schema_version") != SCHEMA_VERSION:
            raise ValueError("Evidence metadata does not match the task or schema.")
        if meta.get("index_sha256") != file_sha256(index):
            raise ValueError("Evidence index changed since its metadata was written.")
        if not isinstance(meta.get("package"), dict):
            raise ValueError("Evidence metadata is missing package integrity.")
        return copy.deepcopy(meta["package"])
    summary = index.with_name("summary.json")
    if index.name in ("task.ndjson", "unresolved.ndjson", "point-unassigned.ndjson") and summary.exists():
        meta = json.loads(summary.read_text(encoding="utf-8-sig"))
        if meta.get("task") != task:
            raise ValueError("Task package summary does not match --task-id.")
        expected = meta.get("artifact_sha256", {}).get(index.name)
        if expected and expected != file_sha256(index):
            raise ValueError("Task package index changed since collection.")
        return summarize_integrity(meta, verified=bool(expected))
    return summarize_integrity()


def refine_integrity(package, counts, filters):
    result = copy.deepcopy(package)
    result.setdefault("filters", []).append(filters)
    omitted = counts.get("evidence_output_records_omitted", 0)
    result["derived_output_omitted"] = result.get("derived_output_omitted", 0) + omitted
    excluded = counts.get("untimed_payloads_excluded", 0)
    result["untimed_payloads_excluded"] = result.get("untimed_payloads_excluded", 0) + excluded
    if omitted:
        result["status"] = "incomplete"
    if omitted or excluded or any(filters.values()):
        result["negative_conclusion_blocked"] = True
    return result


def save_index_metadata(index, task, package, parent):
    payload = {
        "schema_version": SCHEMA_VERSION, "task": task,
        "index_sha256": file_sha256(index), "parent_index": str(Path(parent).resolve()),
        "package": package,
    }
    with sidecar_path(index).open("x", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
