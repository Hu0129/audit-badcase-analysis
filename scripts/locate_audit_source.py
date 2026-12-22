#!/usr/bin/env python3
"""Verify known local source files and refresh literal anchors without searching a repository."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

DEFAULT_ROUTES = Path(__file__).resolve().parents[1] / "references" / "source-locations.json"
MAX_SOURCE = 8 * 1024 * 1024


def revision(root):
    try:
        result = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"],
                                capture_output=True, text=True, timeout=10, check=False)
        return result.stdout.strip() if result.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def locate(root, point, routes=DEFAULT_ROUTES, baseline=None):
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError("Source root must be an existing authorized local directory.")
    config_bytes = Path(routes).read_bytes()
    config = json.loads(config_bytes)
    points = config["points"]
    selected = list(points) if point == "all" else [point]
    if any(name not in points for name in selected):
        raise ValueError("Unknown audit point.")
    old = json.loads(Path(baseline).read_text(encoding="utf8")) if baseline else {}
    config_hash = hashlib.sha256(config_bytes).hexdigest()
    old_points = old.get("points", {}) if old.get("routes_sha256") == config_hash else {}
    result = {"schema_version": 1, "source_root": str(root), "revision": revision(root),
              "routes_sha256": config_hash, "points": {},
              "deployment_revision_verified": False,
              "scope": "Known source anchors only; file hashes describe this local snapshot, not deployment."}
    for name in selected:
        previous = {item["path"]: item for item in old_points.get(name, [])}
        entries = []
        for spec in points[name]:
            path = (root / spec["path"]).resolve()
            if not path.is_relative_to(root):
                raise ValueError("Source location escapes the authorized root.")
            item = {"path": spec["path"], "absolute_path": str(path)}
            if not path.is_file():
                item.update(status="missing", anchors=[], missing_anchors=list(spec["anchors"]))
                entries.append(item)
                continue
            before = path.stat()
            with path.open("rb") as handle:
                raw = handle.read(MAX_SOURCE + 1)
            if len(raw) > MAX_SOURCE:
                raise ValueError("Known source file exceeds the source inspection limit.")
            after = path.stat()
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise ValueError("Source changed during inspection.")
            digest = hashlib.sha256(raw).hexdigest()
            cached = previous.get(spec["path"])
            if cached and cached.get("sha256") == digest:
                item.update(sha256=digest, status="unchanged", anchors=cached["anchors"],
                            missing_anchors=cached["missing_anchors"])
            else:
                lines = raw.decode("utf-8-sig").splitlines()
                anchors, missing = [], []
                for label, literal in spec["anchors"].items():
                    matches = [i for i, line in enumerate(lines, 1) if literal in line]
                    anchors.append({"label": label, "literal": literal, "lines": matches,
                                    "unique": len(matches) == 1})
                    if not matches:
                        missing.append(label)
                item.update(sha256=digest, status="changed" if cached else "indexed",
                            anchors=anchors, missing_anchors=missing)
            entries.append(item)
        result["points"][name] = entries
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--point", required=True)
    parser.add_argument("--routes", type=Path, default=DEFAULT_ROUTES)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        if args.output and args.output.exists():
            raise FileExistsError("Use a new output file; source indexes are not overwritten.")
        result = locate(args.root, args.point, args.routes, args.baseline)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            with args.output.open("x", encoding="utf8") as handle:
                json.dump(result, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
