#!/usr/bin/env python3
"""Resolve an audit-point name to its dedicated analysis Skill."""

import argparse
import json
from pathlib import Path


def load_registry(path: Path):
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def resolve(registry, point: str):
    normalized = point.strip().casefold()
    for item in registry.get("points", []):
        values = [item.get("id", ""), *item.get("names", [])]
        if normalized in {str(value).strip().casefold() for value in values if value}:
            return item
    fallback = next((item for item in registry.get("points", [])
                     if item.get("id") == registry.get("default_point")), None)
    if fallback is None:
        raise ValueError("Registry has no default point.")
    return fallback


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--point", required=True)
    parser.add_argument("--registry", type=Path,
                        default=Path(__file__).resolve().parents[1] / "audit_points" / "registry.json")
    args = parser.parse_args(argv)
    try:
        registry = load_registry(args.registry)
        item = resolve(registry, args.point)
        print(json.dumps({
            "requested": args.point,
            "matched": item.get("id") != registry.get("default_point"),
            "point": item,
            "skill_path": str((args.registry.parent.parent / item["skill"]).resolve()),
        }, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
        parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
