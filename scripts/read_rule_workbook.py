#!/usr/bin/env python3
"""Read every populated rule cell without altering the source workbook."""

import argparse
import hashlib
import json
from pathlib import Path

import openpyxl


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("input", type=Path)
    p.add_argument("--output", type=Path)
    p.add_argument("--sheet")
    p.add_argument("--rows", help="Inclusive worksheet row range, e.g. 250:260")
    p.add_argument("--catalog", action="store_true", help="Deduplicate repeated cell values by column, retaining row references.")
    args = p.parse_args()
    source = args.input.resolve()
    workbook = openpyxl.load_workbook(source, data_only=False)
    result = {"source": str(source), "sha256": hashlib.sha256(source.read_bytes()).hexdigest(), "sheets": []}
    for sheet in workbook:
        rows = []
        for row in sheet:
            cells = [{"cell": c.coordinate, "value": c.value, "comment": c.comment.text if c.comment else None}
                     for c in row if c.value is not None or c.comment]
            if cells:
                rows.append({"row": row[0].row, "hidden": bool(sheet.row_dimensions[row[0].row].hidden), "cells": cells})
        result["sheets"].append({"name": sheet.title, "state": sheet.sheet_state, "rows": rows})
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as handle:
            json.dump(result, handle, ensure_ascii=False, indent=2, default=str)
    selected = [s for s in result["sheets"] if not args.sheet or s["name"] == args.sheet]
    if args.rows:
        first, last = map(int, args.rows.split(":"))
        for s in selected:
            s["rows"] = [r for r in s["rows"] if first <= r["row"] <= last]
    if args.catalog:
        for sheet in selected:
            columns = {}
            for row in sheet["rows"]:
                for cell in row["cells"]:
                    column = "".join(c for c in cell["cell"] if c.isalpha())
                    value = json.dumps(cell["value"], ensure_ascii=False, default=str)
                    columns.setdefault(column, {}).setdefault(value, []).append(cell["cell"])
                    if cell["comment"]:
                        columns.setdefault("COMMENTS", {})[json.dumps(cell["comment"], ensure_ascii=False)] = [cell["cell"]]
            print(json.dumps({"sheet": sheet["name"], "rows": len(sheet["rows"]), "columns": columns}, ensure_ascii=False))
    else:
        for sheet in selected:
            for row in sheet["rows"]:
                print(json.dumps({"sheet": sheet["name"], **row}, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
