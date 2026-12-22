#!/usr/bin/env python3
"""Unified batch and single-task entry point for audit log analysis."""

from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import re
import sys

import fetch_false_report_annotations as annotations
from download_source_material import download as download_material
from prepare_task_package import prepare
from search_log_evidence import search_index
from select_audit_point import load_registry, resolve


ROOT = Path(__file__).resolve().parents[1]
REGISTRY = ROOT / "audit_points" / "registry.json"


def safe_name(value: str) -> str:
    name = re.sub(r"[^\w\u4e00-\u9fff.-]+", "_", str(value), flags=re.UNICODE).strip("._")
    return name[:100] or "unnamed"


def write_new_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def make_output_dir(path: Path):
    path = path.expanduser().resolve()
    path.mkdir(parents=True, exist_ok=False)
    return path


def collect_response(args):
    if args.input_json:
        if args.allow_network:
            raise ValueError("--input-json and --allow-network cannot be used together.")
        return annotations.load_saved_response(args.input_json)
    if not args.allow_network:
        raise ValueError("Live annotation lookup requires explicit --allow-network.")
    token = annotations.get_token(prompt=not args.no_prompt_token)
    return annotations.fetch_rows(args.start_date, args.end_date, token, page_size=args.page_size)


def batch_prepare(args):
    response = collect_response(args)
    output_dir = make_output_dir(args.output_dir)
    rows = response["rows"]
    groups = []
    log_template = {}
    for group_name, group_rows in annotations.group_rows(rows):
        task_map = {}
        unassigned_annotations = []
        for row in group_rows:
            task_id = str(row.get("task_id") or "").strip()
            if not task_id:
                unassigned_annotations.append({
                    "id": row.get("id"),
                    "audit_point_code": row.get("audit_point_code"),
                    "audit_point_name": row.get("audit_point_name"),
                })
                continue
            task = task_map.setdefault(task_id, {
                "task_id": task_id,
                "point_names": [],
                "pages": [],
                "annotation_count": 0,
                "annotations": [],
            })
            task["annotation_count"] += 1
            point_name = str(row.get("audit_point_name") or "").strip()
            if point_name and point_name not in task["point_names"]:
                task["point_names"].append(point_name)
            positions = row.get("positions")
            normalized_positions = []
            if isinstance(positions, list):
                for position in positions:
                    if not isinstance(position, dict):
                        continue
                    page = position.get("page_number", position.get("page"))
                    if isinstance(page, int) and page > 0 and page not in task["pages"]:
                        task["pages"].append(page)
                    normalized_positions.append({
                        "page": page,
                        "bbox": position.get("bbox"),
                        "match_text": position.get("match_text"),
                        "text": position.get("text"),
                    })
            task["annotations"].append({
                "id": row.get("id"),
                "audit_task_id": row.get("audit_task_id"),
                "annotation_id": row.get("annotation_id"),
                "audit_point_code": row.get("audit_point_code"),
                "audit_point_name": point_name or None,
                "annotation_type_name": row.get("annotation_type_name"),
                "content": row.get("content"),
                "positions": normalized_positions,
            })
        for task in task_map.values():
            task["pages"].sort()
            task["point_names"].sort()
        groups.append({
            "name": group_name,
            "annotation_count": len(group_rows),
            "task_count": len(task_map),
            "unassigned_annotation_count": len(unassigned_annotations),
            "unassigned_annotations": unassigned_annotations,
            "tasks": sorted(task_map.values(), key=lambda item: annotations.task_sort_key(item["task_id"])),
            "status": "awaiting-manual-logs",
        })
        log_template[group_name] = []

    manifest = {
        "schema_version": 1,
        "mode": "batch",
        "created_at": datetime.now().astimezone().isoformat(),
        "query": {
            "start_date": args.start_date,
            "end_date": args.end_date,
            "finding_type": "FALSE_REPORT",
            "source": "saved-json" if args.input_json else "read-only-api",
        },
        "annotation_count": response["total"],
        "groups": groups,
        "next_step": "Fill logs-to-add.json with explicit local log paths per group, then run batch analyze.",
    }
    report = annotations.render_markdown(response, args.start_date, args.end_date)
    with (output_dir / "false-report-annotations-by-audit-point.md").open(
            "x", encoding="utf-8", newline="\n") as handle:
        handle.write(report)
    write_new_json(output_dir / "batch-manifest.json", manifest)
    write_new_json(output_dir / "logs-to-add.json", log_template)
    print(json.dumps({
        "mode": "batch-prepared",
        "output_dir": str(output_dir),
        "report": str(output_dir / "false-report-annotations-by-audit-point.md"),
        "manifest": str(output_dir / "batch-manifest.json"),
        "logs_template": str(output_dir / "logs-to-add.json"),
        "annotations": response["total"],
        "groups": len(groups),
        "tasks": sum(group["task_count"] for group in groups),
        "next": "Manually add local log file paths to logs-to-add.json, then run audit_entry.py batch analyze --manifest <batch-manifest.json> --logs-json <logs-to-add.json>.",
    }, ensure_ascii=False, indent=2))
    return 0


def load_json(path: Path, description: str):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        raise ValueError(f"Unable to read {description} as JSON.") from None


def validate_log_mapping(manifest, mapping_path: Path):
    mapping = load_json(mapping_path, "log mapping")
    if not isinstance(mapping, dict):
        raise ValueError("Log mapping must be a JSON object keyed by group name.")
    groups = {group["name"]: group for group in manifest.get("groups", [])}
    unknown = set(mapping) - set(groups)
    if unknown:
        raise ValueError("Log mapping contains unknown audit-point groups.")
    resolved = {}
    for group_name, raw_paths in mapping.items():
        if isinstance(raw_paths, str):
            raw_paths = [raw_paths]
        if not isinstance(raw_paths, list) or any(not isinstance(item, str) for item in raw_paths):
            raise ValueError(f"Log paths for group {group_name!r} must be a list of local paths.")
        paths = []
        for raw_path in raw_paths:
            raw_path = raw_path.strip()
            if not raw_path:
                continue
            if re.match(r"(?i)^https?://", raw_path):
                raise ValueError("Only explicitly supplied local log files are accepted; URLs are not fetched.")
            path = Path(raw_path).expanduser()
            if not path.is_absolute():
                path = mapping_path.parent / path
            path = path.resolve()
            if not path.is_file():
                raise ValueError(f"Supplied log file does not exist or is not a file: {raw_path}")
            paths.append(path)
        resolved[group_name] = paths
    return resolved


def unique_run_dir(parent: Path):
    base = parent / ("analysis-run-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
    candidate = base
    suffix = 1
    while candidate.exists():
        candidate = parent / f"{base.name}-{suffix:02d}"
        suffix += 1
    candidate.mkdir(parents=False, exist_ok=False)
    return candidate


def route_for(point_name, registry):
    route = resolve(registry, point_name)
    return {
        "id": route["id"],
        "matched": route["id"] != registry.get("default_point"),
        "skill": route["skill"],
        "branch": route["branch"],
        "status": route.get("status"),
    }


def batch_analyze(args):
    manifest = load_json(args.manifest, "batch manifest")
    if manifest.get("schema_version") != 1 or manifest.get("mode") != "batch":
        raise ValueError("Unsupported batch manifest.")
    mapping = validate_log_mapping(manifest, args.logs_json)
    registry = load_registry(REGISTRY)
    output_dir = unique_run_dir(args.manifest.resolve().parent)
    cache_root = output_dir / "task-packages"
    evidence_root = output_dir / "audit-point-evidence"
    result_groups = []
    for group in manifest.get("groups", []):
        group_name = group["name"]
        log_paths = mapping.get(group_name, [])
        group_result = {
            "name": group_name,
            "annotation_count": group.get("annotation_count", 0),
            "tasks": [],
        }
        if not log_paths:
            group_result["status"] = "missing-logs"
            group_result["tasks"] = [{
                "task_id": task.get("task_id"),
                "feedback_pages": task.get("pages", []),
                "annotation_count": task.get("annotation_count", 0),
                "status": "skipped-missing-log",
            } for task in group.get("tasks", [])]
            result_groups.append(group_result)
            continue
        group_result["status"] = "processed"
        for task in group.get("tasks", []):
            task_id = task["task_id"]
            package = prepare(log_paths, task_id, cache_root, encoding=args.encoding,
                              force=False, progress=args.progress)
            task_dir = evidence_root / safe_name(group_name) / safe_name(task_id)
            task_dir.mkdir(parents=True, exist_ok=False)
            point_results = []
            point_names = task.get("point_names") or [group_name]
            for point_name in point_names:
                route = route_for(point_name, registry)
                point_file = task_dir / f"{safe_name(point_name)}.ndjson"
                search = search_index(
                    package["task_index"], task_id, point=point_name, limit=8,
                    excerpt=1200, output=point_file,
                )
                point_results.append({
                    "point_name": point_name,
                    "route": route,
                    "evidence_index": str(point_file.resolve()),
                    "metadata": str(Path(str(point_file) + ".meta.json").resolve()),
                    "matched_records": search["counts"].get("matched_records", 0),
                    "package": search["package"],
                })
            group_result["tasks"].append({
                "task_id": task_id,
                "feedback_pages": task.get("pages", []),
                "annotation_count": task.get("annotation_count", 0),
                "annotations": task.get("annotations", []),
                "task_index": package["task_index"],
                "task_package": package["output"],
                "package": package["package"],
                "points": point_results,
            })
        result_groups.append(group_result)

    run_manifest = {
        "schema_version": 1,
        "mode": "batch-analysis-ready",
        "source_manifest": str(args.manifest.resolve()),
        "log_mapping": str(args.logs_json.resolve()),
        "output_dir": str(output_dir.resolve()),
        "groups": result_groups,
    }
    write_new_json(output_dir / "analysis-ready.json", run_manifest)
    lines = [
        "# 批量审核分析入口结果",
        "",
        "本工具已完成任务包采集和审核点证据筛选。它不替代主 Skill 的业务语义分析；继续分析时逐个读取对应审核点 Skill、NDJSON 和 `.meta.json`。",
        "",
        f"证据目录：`{output_dir.resolve()}`",
        "",
    ]
    for group in result_groups:
        lines.extend([f"## {group['name']}", ""])
        if group.get("unassigned_annotation_count"):
            lines.extend([
                f"未分配任务号注解：{group['unassigned_annotation_count']} 条；未自动分析，请人工确认任务号后补充日志。",
                "",
            ])
        if group["status"] == "missing-logs":
            lines.extend(["状态：缺少人工提供的日志；未搜索其他位置，也未作 Badcase 归因。", ""])
            continue
        for task in group["tasks"]:
            lines.extend([
                f"### {task['task_id']}",
                f"- 反馈页：{', '.join('p' + str(page) for page in task['feedback_pages']) or '-'}",
                f"- 任务包：`{task['task_index']}`",
            ])
            for point in task["points"]:
                lines.extend([
                    f"- 审核点：{point['point_name']}；证据记录：{point['matched_records']}",
                    f"- 路由 Skill：`{point['route']['skill']}`",
                    f"- 证据索引：`{point['evidence_index']}`",
                    f"- 完整性元数据：`{point['metadata']}`",
                ])
            lines.append("")
    with (output_dir / "START_ANALYSIS.md").open("x", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines).rstrip() + "\n")
    print(json.dumps({
        "mode": "batch-analysis-ready",
        "output_dir": str(output_dir.resolve()),
        "manifest": str((output_dir / "analysis-ready.json").resolve()),
        "start_analysis": str((output_dir / "START_ANALYSIS.md").resolve()),
        "processed_groups": sum(group["status"] == "processed" for group in result_groups),
        "missing_log_groups": sum(group["status"] == "missing-logs" for group in result_groups),
        "tasks": sum(len(group["tasks"]) for group in result_groups),
    }, ensure_ascii=False, indent=2))
    return 0


def single_task(args):
    if not args.task_id.strip() or not args.point.strip() or not args.feedback.strip():
        raise ValueError("Task ID, audit point and feedback must be non-empty.")
    if any(page < 1 for page in args.page):
        raise ValueError("Pages are 1-based positive integers.")
    if args.fetch_material and (not args.audit_task_id or not args.environment or not args.allow_network):
        raise ValueError("Material download requires --audit-task-id, --environment and --allow-network.")
    if args.allow_network and not args.fetch_material:
        raise ValueError("--allow-network is only used with --fetch-material in single mode.")
    registry = load_registry(REGISTRY)
    route = route_for(args.point, registry)
    paths = []
    for raw_path in args.log:
        path = Path(raw_path).expanduser().resolve()
        if not path.is_file():
            raise ValueError(f"Supplied log file does not exist or is not a file: {raw_path}")
        paths.append(path)
    output_dir = make_output_dir(args.output_dir)
    package = prepare(paths, args.task_id, output_dir / "task-packages",
                      encoding=args.encoding, force=False, progress=args.progress)
    point_file = output_dir / "point-evidence.ndjson"
    search = search_index(
        package["task_index"], args.task_id, point=args.point, limit=12,
        excerpt=1600, output=point_file,
    )
    material = None
    if args.fetch_material:
        material = download_material(
            args.task_id, args.audit_task_id, args.environment, args.material_kind,
            output_dir / "material-evidence", allow_network=True,
        )
    brief = {
        "schema_version": 1,
        "mode": "single-analysis-ready",
        "task_id": args.task_id,
        "audit_point": args.point,
        "route": route,
        "pages": sorted(set(args.page)),
        "feedback": args.feedback,
        "environment": args.environment,
        "audit_task_id": args.audit_task_id,
        "execution_batch": args.execution_batch,
        "expected": args.expected,
        "actual": args.actual,
        "logs": [str(path) for path in paths],
        "task_index": package["task_index"],
        "point_evidence": str(point_file.resolve()),
        "point_evidence_metadata": str(Path(str(point_file) + ".meta.json").resolve()),
        "matched_records": search["counts"].get("matched_records", 0),
        "package": search["package"],
        "material_evidence": material,
    }
    write_new_json(output_dir / "analysis-ready.json", brief)
    page_text = ", ".join(f"p{page}" for page in brief["pages"]) or "未提供"
    markdown = "\n".join([
        "# 单任务审核分析入口",
        "",
        f"- TaskID：`{args.task_id}`",
        f"- 审核点：{args.point}",
        f"- 反馈页：{page_text}",
        f"- 环境/执行批次：{args.environment or '-'} / {args.execution_batch or '-'}",
        f"- 反馈：{args.feedback}",
        f"- 预期/实际：{args.expected or '-'} / {args.actual or '-'}",
        f"- 对应审核点 Skill：`{route['skill']}`",
        f"- 原材料：{('`' + material['path'] + '`') if material else '未获取'}",
        f"- 任务证据包：`{package['task_index']}`",
        f"- 审核点证据：`{point_file.resolve()}`",
        f"- 完整性元数据：`{Path(str(point_file) + '.meta.json').resolve()}`",
        f"- 匹配记录数：{search['counts'].get('matched_records', 0)}",
        "",
        "下一步：主 Skill 按路由读取对应审核点 Skill 和审核点证据索引，按 `diagnosis.md` 输出规范完成语义分析。页码是反馈焦点，不是首次采集过滤条件。",
        "",
    ])
    with (output_dir / "START_ANALYSIS.md").open("x", encoding="utf-8", newline="\n") as handle:
        handle.write(markdown)
    print(json.dumps({
        "mode": "single-analysis-ready",
        "output_dir": str(output_dir.resolve()),
        "route": route,
        "task_index": package["task_index"],
        "point_evidence": str(point_file.resolve()),
        "material_evidence": material,
        "start_analysis": str((output_dir / "START_ANALYSIS.md").resolve()),
        "matched_records": search["counts"].get("matched_records", 0),
        "package_status": search["package"]["status"],
    }, ensure_ascii=False, indent=2))
    return 0


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    batch = modes.add_parser("batch", help="Batch false-report query and analysis preparation.")
    batch_modes = batch.add_subparsers(dest="batch_action", required=True)

    prepare_parser = batch_modes.add_parser("prepare", help="Query false reports and create a log-input manifest.")
    prepare_parser.add_argument("--start-date", required=True)
    prepare_parser.add_argument("--end-date", required=True)
    prepare_parser.add_argument("--output-dir", required=True, type=Path)
    prepare_parser.add_argument("--page-size", type=int, default=annotations.DEFAULT_PAGE_SIZE)
    prepare_parser.add_argument("--input-json", type=Path)
    prepare_parser.add_argument("--allow-network", action="store_true")
    prepare_parser.add_argument("--no-prompt-token", action="store_true")
    prepare_parser.add_argument("--progress", action="store_true")

    analyze_parser = batch_modes.add_parser("analyze", help="Build per-task and per-point evidence from manually supplied local logs.")
    analyze_parser.add_argument("--manifest", required=True, type=Path)
    analyze_parser.add_argument("--logs-json", required=True, type=Path)
    analyze_parser.add_argument("--encoding", default="utf-8-sig")
    analyze_parser.add_argument("--progress", action="store_true")

    single = modes.add_parser("single", help="Prepare a single task and audit-point evidence package.")
    single.add_argument("--task-id", required=True)
    single.add_argument("--point", required=True)
    single.add_argument("--page", type=int, action="append", default=[])
    single.add_argument("--feedback", required=True)
    single.add_argument("--log", required=True, action="append")
    single.add_argument("--output-dir", required=True, type=Path)
    single.add_argument("--environment", default="")
    single.add_argument("--audit-task-id", default="")
    single.add_argument("--fetch-material", action="store_true")
    single.add_argument("--material-kind", choices=("original", "review-pdf"), default="original")
    single.add_argument("--allow-network", action="store_true")
    single.add_argument("--execution-batch", default="")
    single.add_argument("--expected", default="")
    single.add_argument("--actual", default="")
    single.add_argument("--encoding", default="utf-8-sig")
    single.add_argument("--progress", action="store_true")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.mode == "batch" and args.batch_action == "prepare":
            return batch_prepare(args)
        if args.mode == "batch" and args.batch_action == "analyze":
            return batch_analyze(args)
        return single_task(args)
    except (OSError, ValueError, KeyError, TypeError, annotations.ToolError) as error:
        parser.exit(2, f"ERROR: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
